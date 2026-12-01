"""``http.auth``: how a public request proves who it is (token, cloudflare, off). Cloudflare Access tokens are signed
here with a key made in the test, and the key set is served by an injected fetcher: nothing reaches
cloudflareaccess.com. Requests go to the app in-process with the headers the proxy would send."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from server._server_helpers import write_config
from starlette.responses import PlainTextResponse
from starlette.testclient import TestClient
from starlette.websockets import WebSocket, WebSocketDisconnect

from m17bench.cli import build_parser, main
from m17bench.cli._common import CliError
from m17bench.cli.serve import run_serve
from m17bench.config import ConfigError, HttpAuth, http_auth, load_config, normalise_team
from m17bench.daemon import Daemon
from m17bench.secret import TokenSource, cookie_for
from m17bench.server.app import create_app
from m17bench.server.auth import COOKIE, AuthMiddleware
from m17bench.server.cloudflare import AccessVerifier

HOST = "m17.example.test"
BASE = f"https://{HOST}/m17/"
ORIGIN = f"https://{HOST}"
TEAM = "benchteam"
ISSUER = f"https://{TEAM}.cloudflareaccess.com"
AUD = "a" * 64
TOKEN = "0" * 32
PUBLIC = {"host": HOST, "x-forwarded-proto": "https"}
CF_LOG = "m17bench.server.cloudflare"


class _Tokens:
    def current(self) -> str:
        return TOKEN


def _key(kid: str) -> tuple[rsa.RSAPrivateKey, dict]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
    return private, {**jwk, "kid": kid, "alg": "RS256", "use": "sig"}


KEY, JWK = _key("kid-1")
OTHER, OTHER_JWK = _key("kid-2")


def assertion(*, key=KEY, kid: str = "kid-1", **claims) -> str:
    now = int(time.time())
    body = {"iss": ISSUER, "aud": [AUD], "exp": now + 300, "iat": now, "nbf": now - 5, "email": "op@example.test"}
    body.update(claims)
    return jwt.encode({k: v for k, v in body.items() if v is not None}, key, algorithm="RS256", headers={"kid": kid})


class FakeKeys:
    """The team's certs endpoint: ``keys`` is the JWKS it serves; ``fail`` makes it unreachable."""

    def __init__(self, *jwks: dict) -> None:
        self.keys = list(jwks or [JWK])
        self.fail = False
        self.urls: list[str] = []

    async def __call__(self, url: str) -> dict:
        self.urls.append(url)
        if self.fail:
            raise OSError("unreachable")
        return {"keys": self.keys, "public_cert": {"kid": "x", "cert": "..."}}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def _echo(scope, receive, send) -> None:
    if scope["type"] == "websocket":
        ws = WebSocket(scope, receive, send)
        await ws.accept()
        await ws.send_text("ok")
        await ws.close()
        return
    await PlainTextResponse("ok")(scope, receive, send)


def guarded(mode: str, *, keys: FakeKeys | None = None, clock=None, transmit: bool = False, days: float = 365):
    """The middleware around an app that answers ``ok``, with a public URL and the given ``http.auth``."""
    verifier = None
    if mode == "cloudflare":
        verifier = AccessVerifier(TEAM, AUD, fetch_keys=keys or FakeKeys(), clock=clock or Clock())
    auth = HttpAuth(mode=mode, team=TEAM if mode == "cloudflare" else None, aud=AUD, cookie_days=days)
    app = AuthMiddleware(
        _echo,
        bind="127.0.0.1",
        tokens=_Tokens(),
        public_url=BASE,
        public_transmit=transmit,
        auth=auth,
        verifier=verifier,
    )
    return TestClient(app, base_url="http://127.0.0.1")


def cf(token: str | None = None, **extra: str) -> dict[str, str]:
    return {**PUBLIC, "cf-access-jwt-assertion": token or assertion(), **extra}


# -- cloudflare ---------------------------------------------------------------------------------------------------


def test_cloudflare_admits_a_valid_assertion_and_no_cookie_is_needed() -> None:
    keys = FakeKeys()
    client = guarded("cloudflare", keys=keys)
    r = client.get("/api/status", headers=cf())
    assert r.status_code == 200 and r.text == "ok"
    assert keys.urls == [f"{ISSUER}/cdn-cgi/access/certs"]
    assert client.get("/", headers=cf()).status_code == 200  # the page too
    r = client.put("/api/links/x/capture", headers=cf(origin=ORIGIN))
    assert r.status_code == 200
    assert len(keys.urls) == 1  # cached
    # A single string audience is as good as a list.
    assert client.get("/api/status", headers=cf(assertion(aud=AUD))).status_code == 200


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(lambda: assertion(iss="https://other.cloudflareaccess.com"), id="wrong-iss"),
        pytest.param(lambda: assertion(exp=int(time.time()) - 120), id="expired"),
        pytest.param(lambda: assertion(nbf=int(time.time()) + 600), id="not-yet"),
        pytest.param(lambda: assertion(key=OTHER), id="bad-signature"),
        pytest.param(lambda: assertion(exp=None), id="no-exp"),
        pytest.param(
            lambda: jwt.encode({"iss": ISSUER, "aud": AUD}, "s" * 32, algorithm="HS256", headers={"kid": "kid-1"}),
            id="hs256",
        ),
        pytest.param(lambda: "not-a-jwt", id="garbage"),
        pytest.param(lambda: "", id="empty"),
    ],
)
def test_cloudflare_refuses_bad_assertions(token) -> None:
    client = guarded("cloudflare")
    r = client.get("/api/status", headers={**PUBLIC, "cf-access-jwt-assertion": token()})
    assert r.status_code == 401
    assert r.json() == {
        "error": "Sign in through Cloudflare Access: this request has no valid Cloudflare Access token",
        "auth": "cloudflare",
    }


def test_cloudflare_missing_header_and_cookie_or_pairing_are_not_enough() -> None:
    client = guarded("cloudflare")
    cookie = {"cookie": f"{COOKIE}={cookie_for(TOKEN)}"}
    for path in ("/api/status", "/"):
        assert client.get(path, headers=PUBLIC).status_code == 401
        assert client.get(path, headers={**PUBLIC, **cookie}).status_code == 401
    r = client.get(
        "/api/status",
        headers=[*PUBLIC.items(), ("cf-access-jwt-assertion", assertion()), ("cf-access-jwt-assertion", assertion())],
    )
    assert r.status_code == 401
    # ?t= on the public URL is refused like any other public use of the token, and sets no cookie.
    r = client.get("/", params={"t": TOKEN}, headers=cf())
    assert r.status_code == 403 and r.json()["refusal"] == "public_bearer" and "set-cookie" not in r.headers


def test_cloudflare_wrong_audience_is_refused_and_warned_once(caplog: pytest.LogCaptureFixture) -> None:
    client = guarded("cloudflare")
    other = "b" * 64
    with caplog.at_level(logging.WARNING, logger=CF_LOG):
        for _ in range(3):
            r = client.get("/api/status", headers=cf(assertion(aud=[other])))
            assert r.status_code == 401 and r.json()["auth"] == "cloudflare"
    warnings = [rec.getMessage() for rec in caplog.records if rec.name == CF_LOG]
    assert len(warnings) == 1
    assert other in warnings[0] and "op@example.test" not in warnings[0]
    assert "eyJ" not in warnings[0]  # never the token itself


def test_cloudflare_unknown_kid_refetches_once_a_minute() -> None:
    keys, clock = FakeKeys(), Clock()
    client = guarded("cloudflare", keys=keys, clock=clock)
    assert client.get("/api/status", headers=cf()).status_code == 200
    assert len(keys.urls) == 1
    # Cloudflare rotates its keys: a token signed with a new one makes one refetch.
    keys.keys = [JWK, OTHER_JWK]
    clock.now += 61
    assert client.get("/api/status", headers=cf(assertion(key=OTHER, kid="kid-2"))).status_code == 200
    assert len(keys.urls) == 2
    # An unknown kid within the minute does not fetch again.
    for _ in range(3):
        assert client.get("/api/status", headers=cf(assertion(kid="kid-9"))).status_code == 401
    assert len(keys.urls) == 2
    clock.now += 61
    assert client.get("/api/status", headers=cf(assertion(kid="kid-9"))).status_code == 401
    assert len(keys.urls) == 3


def test_cloudflare_keys_unreachable_is_503() -> None:
    keys, clock = FakeKeys(), Clock()
    keys.fail = True
    client = guarded("cloudflare", keys=keys, clock=clock)
    r = client.get("/api/status", headers=cf())
    assert r.status_code == 503 and r.json() == {"error": "could not fetch Cloudflare Access keys"}
    keys.fail = False
    clock.now += 10  # a failed fetch is retried sooner than a good one
    assert client.get("/api/status", headers=cf()).status_code == 200


def test_cloudflare_local_requests_still_need_the_token() -> None:
    client = guarded("cloudflare")
    # The assertion means nothing locally.
    local = {"cf-access-jwt-assertion": assertion()}
    assert client.get("/api/status", headers=local).status_code == 401
    assert client.get("/api/status", headers={"authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert client.get("/api/status", headers={"cookie": f"{COOKIE}={cookie_for(TOKEN)}"}).status_code == 200
    r = client.get("/", params={"t": TOKEN})  # pairing stays available locally
    assert r.status_code == 200 and r.headers["set-cookie"].startswith("m17bench=")


@pytest.mark.parametrize("mode", ["cloudflare", "off"])
def test_every_other_public_rule_holds(mode: str) -> None:
    client = guarded(mode)
    proof = cf() if mode == "cloudflare" else dict(PUBLIC)
    # Bearer is refused on the public URL, even the right token.
    r = client.get("/api/status", headers={**proof, "authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 403 and r.json()["refusal"] == "public_bearer"
    # Writes need the public Origin.
    for origin in (None, f"http://{HOST}", "https://evil.example.test"):
        extra = {} if origin is None else {"origin": origin}
        r = client.put("/api/links/x/capture", headers={**proof, **extra})
        assert r.status_code == 403 and r.json() == {"error": "Origin must match Host"}, origin
    r = client.get("/api/events", headers=proof)
    assert r.status_code == 403  # the event stream needs the Origin too
    # The route allow-list and the transmit switch.
    r = client.get("/api/openapi.json", headers=proof)
    assert r.status_code == 403 and r.json()["refusal"] == "public_route"
    r = client.post("/api/tx/arm", headers={**proof, "origin": ORIGIN})
    assert r.status_code == 403 and r.json()["refusal"] == "public_transmit"
    allowed = guarded(mode, transmit=True)
    assert allowed.post("/api/tx/arm", headers={**proof, "origin": ORIGIN}).status_code == 200
    # Host is still checked.
    assert client.get("/api/status", headers={**proof, "host": "evil.example.test"}).status_code == 400
    # Websockets: Origin and the allow-list.
    with client.websocket_connect("/api/ws", headers={**proof, "origin": ORIGIN}) as ws:
        assert ws.receive_text() == "ok"
    for path, origin in (("/api/ws", "https://evil.example.test"), ("/ws", ORIGIN)):
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, headers={**proof, "origin": origin}):
            pass


# -- off ----------------------------------------------------------------------------------------------------------


def test_off_admits_public_requests_with_nothing_and_local_still_needs_the_token() -> None:
    client = guarded("off")
    assert client.get("/api/status", headers=PUBLIC).status_code == 200
    assert client.put("/api/links/x/capture", headers={**PUBLIC, "origin": ORIGIN}).status_code == 200
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status", headers={"authorization": f"Bearer {TOKEN}"}).status_code == 200
    r = client.get("/", params={"t": TOKEN}, headers=PUBLIC)  # no pairing on the public URL
    assert r.status_code == 403 and "set-cookie" not in r.headers


# -- token --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("days", [365, 30, 0.5])
def test_token_mode_cookie_has_a_lifetime(days: float) -> None:
    client = guarded("token", days=days)
    for headers in (PUBLIC, {}):
        r = client.get("/", params={"t": TOKEN}, headers=headers)
        assert r.status_code == 200
        attributes = {part.strip() for part in r.headers["set-cookie"].lower().split(";")}
        assert f"max-age={int(days * 86400)}" in attributes, headers
        client.cookies.clear()
    # Rotating the token still logs every browser out: the old cookie is no good.
    assert (
        client.get("/api/status", headers={**PUBLIC, "cookie": f"{COOKIE}={cookie_for('1' * 32)}"}).status_code == 401
    )
    assert client.get("/api/status", headers=PUBLIC).status_code == 401


# -- config -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "team"),
    [
        ("benchteam", "benchteam"),
        ("BenchTeam.cloudflareaccess.com", "benchteam"),
        ("https://benchteam.cloudflareaccess.com/", "benchteam"),
        (" bench-team ", "bench-team"),
    ],
)
def test_team_is_normalised(given: str, team: str) -> None:
    assert normalise_team(given) == team


def test_http_auth_config() -> None:
    assert http_auth({}) == HttpAuth(mode="token", cookie_days=365)
    assert http_auth({"auth": "off"}).mode == "off"
    got = http_auth({"auth": "cloudflare", "cloudflare": {"team": f"{TEAM}.cloudflareaccess.com", "aud": f" {AUD} "}})
    assert (got.mode, got.team, got.aud) == ("cloudflare", TEAM, AUD)
    for bad, words in (
        ({"auth": "google"}, "http.auth must be"),
        ({"auth": "cloudflare"}, "http.cloudflare.team"),
        ({"auth": "cloudflare", "cloudflare": {"team": TEAM}}, "http.cloudflare.aud"),
        ({"auth": "cloudflare", "cloudflare": {"aud": AUD}}, "http.cloudflare.team"),
        ({"auth": "cloudflare", "cloudflare": {"team": "a.b.example", "aud": AUD}}, "team name"),
        ({"auth": "cloudflare", "cloudflare": "benchteam"}, "JSON object"),
        ({"cookie_days": 0}, "cookie_days"),
        ({"cookie_days": "365"}, "cookie_days"),
    ):
        with pytest.raises(ConfigError, match=words):
            http_auth(bad)


def test_load_config_and_serve_refuse_a_bad_auth_mode(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    for http in ({"auth": "nope"}, {"auth": "cloudflare", "public_url": BASE}):
        config.write_text(json.dumps({"http": http}))
        with pytest.raises(ConfigError, match="http.auth"):
            load_config(config)
        argv = ["--config", str(config), "serve", "--data", str(tmp_path / "data"), "--port", "0"]
        with pytest.raises(CliError, match="http.auth"):
            asyncio.run(run_serve(build_parser().parse_args(argv)))


# -- the app: status, pairing links, the CLI -------------------------------------------------------------------


def _app(tmp_path: Path, auth: HttpAuth, keys: FakeKeys | None = None) -> tuple[TestClient, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = write_config(tmp_path / "config.json", tmp_path / "data", "127.0.0.1", 9)
    tokens = TokenSource(tmp_path / "data")
    (tmp_path / "data").mkdir(mode=0o700, exist_ok=True)
    verifier = AccessVerifier(TEAM, AUD, fetch_keys=keys or FakeKeys()) if auth.mode == "cloudflare" else None
    app = create_app(
        Daemon(load_config(config), config_path=None, decoders=[]),
        manage=False,
        tokens=tokens,
        port=8770,
        public_url=BASE,
        auth=auth,
        verifier=verifier,
    )
    return TestClient(app, base_url="http://127.0.0.1:8770"), tokens.current()


def test_status_and_pairing_link_in_each_mode(tmp_path: Path) -> None:
    modes = {"token": HttpAuth(), "cloudflare": HttpAuth(mode="cloudflare", team=TEAM, aud=AUD), "off": HttpAuth("off")}
    for mode, auth in modes.items():
        client, token = _app(tmp_path / mode, auth)
        local = {"authorization": f"Bearer {token}"}
        proof = {
            "token": {"cookie": f"{COOKIE}={cookie_for(token)}"},
            "cloudflare": {"cf-access-jwt-assertion": assertion()},
            "off": {},
        }[mode]
        public = client.get("/api/status", headers={**PUBLIC, **proof}).json()["access"]
        assert public == {"public": True, "transmit": False, "auth": mode}
        assert client.get("/api/status", headers=local).json()["access"] == {
            "public": False,
            "transmit": True,
            "auth": mode,
        }
        assert client.get("/api/settings", headers=local).json()["http"]["auth"] == mode
        url = client.get("/api/pair", headers=local).json()["url"]
        if mode == "token":
            assert url == f"{BASE}?t={token}"
        else:  # the public URL needs no pairing: the link is the listen address's
            assert url == f"http://127.0.0.1:8770/?t={token}"


@pytest.mark.parametrize("mode", ["cloudflare", "off"])
def test_pair_cli_gives_the_local_link_when_the_public_url_needs_no_pairing(
    mode: str, tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config = tmp_path / "config.json"
    http = {"public_url": BASE, "auth": mode, "port": 8770}
    if mode == "cloudflare":
        http["cloudflare"] = {"team": TEAM, "aud": AUD}
    config.write_text(json.dumps({"http": http}))
    data = tmp_path / "data"
    assert main(["--config", str(config), "pair", "--json", "--data", str(data)]) == 0
    captured = capsys.readouterr()
    token = (data / "secret").read_text().strip()
    assert json.loads(captured.out)["url"] == f"http://127.0.0.1:8770/?t={token}"
    assert "the public URL needs no pairing" in captured.err


def test_serve_says_how_the_public_url_signs_in(
    fake_reflector, tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server.test_public import serving

    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    async def body() -> None:
        http = {"public_url": BASE, "auth": "off"}
        async with serving(fake_reflector(), tmp_path / "off", http=http) as bench, bench.anon() as anon:
            assert "public URL sign-in: NONE" in bench.out.getvalue()
            r = await anon.get("/api/status", headers={"Host": HOST, "X-Forwarded-Proto": "https"})
            assert r.status_code == 200 and r.json()["access"]["auth"] == "off"
            assert (await anon.get("/api/status")).status_code == 401
        assert "WARNING: http.auth is off" in capsys.readouterr().err
        http = {"public_url": BASE, "auth": "cloudflare", "cloudflare": {"team": TEAM, "aud": AUD}}
        async with serving(fake_reflector(), tmp_path / "cf", http=http) as bench, bench.anon() as anon:
            out = bench.out.getvalue()
            assert f"Cloudflare Access ({TEAM}.cloudflareaccess.com)" in out
            # No header: refused before any key fetch is tried.
            r = await anon.get("/api/status", headers={"Host": HOST, "X-Forwarded-Proto": "https"})
            assert r.status_code == 401
        assert "WARNING" not in capsys.readouterr().err

    asyncio.run(body())
