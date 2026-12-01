"""Token auth for the API: an exact Host check, ``?t=`` pairing that sets an HMAC cookie, Bearer tokens for scripts,
Origin matching Host on writes and WebSockets, and the security headers.

Lifted from the owner's mm9pdy-sdr-workbench (``workbench/server/auth.py``, commit b0ceac0), without its import-map
hash and plug-in CSP.

``public_url`` (config ``http.public_url``) adds one more accepted Host: the name a reverse proxy publishes the web
view under. A request is *public* when its Host is that name, or when a public URL is set and the request carries any
proxy header (a proxy that forgot to set Host sends the listener's own). A public request is the web view's: cookie only
(a Bearer token is refused there, even a valid one), ``?t=`` pairing only on ``GET /``, Origin equal to the public
origin on writes, WebSockets and ``GET /api/events``, and only the routes in ``PUBLIC_ROUTES``. Routes of kind ``static``
(the page at ``/`` and its ``/assets/``) need no cookie or token anywhere: they hold no data, and after a cross-site
login redirect a SameSite=Strict cookie is not sent on the first load. Routes of kind
``transmit`` (arming, sending) are refused unless ``public_transmit``. Routes whose answer depends on the body or the
transmit state check ``request.state.m17bench_public`` themselves.

``auth`` (config ``http.auth``) decides how a public request proves who it is; local requests are the same in every
mode. ``token`` is the above. ``cloudflare`` needs a valid Cloudflare Access JWT (``server.cloudflare``) on every
public request, the page included, and takes no cookie and no ``?t=`` there. ``off`` needs nothing: the gateway's
login is the only one. The Host check, Origin, the route allow-list, the Bearer refusal and the transmit switch hold in
every mode.
"""

import hmac
import re
from html import escape
from urllib.parse import quote, quote_from_bytes, urlencode, urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from m17bench.config import HttpAuth
from m17bench.secret import SecretError, TokenSource, cookie_for
from m17bench.server.cloudflare import HEADER as ACCESS_HEADER
from m17bench.server.cloudflare import AccessDenied, AccessVerifier, KeysUnavailable
from m17bench.server.runtime import authority_host

SECURITY_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'"
    ),
}
_SECURITY_NAMES = {name.lower().encode() for name in SECURITY_HEADERS}
COOKIE = "m17bench"
_NOT_PAIRED = "Not paired: open the pairing link from `m17bench pair`"
_ACCESS_DENIED = "Sign in through Cloudflare Access: this request has no valid Cloudflare Access token"
_KEYS_UNAVAILABLE = "could not fetch Cloudflare Access keys"
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_PROXY_HEADERS = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "cf-connecting-ip",
    "cf-ray",
)
# Every route a public request may reach: (methods, path, kind), the path matched in full against ``scope["path"]``.
# Kind ``static`` is the page and its files (no cookie needed, here or locally); kind ``web`` is the web view's API;
# kind ``transmit`` can arm or send and needs ``http.public_allow_transmit``. A route
# not named here is refused publicly, so a new route stays off the public URL until it is classified (and listed in
# ``tests/server/test_public.py``). A WebSocket is matched as ``GET``.
PUBLIC_ROUTES = tuple(
    (frozenset(methods.split()), re.compile(path), kind)
    for methods, path, kind in (
        ("GET", r"/", "static"),
        ("GET", r"/assets/.+", "static"),
        ("GET", r"/api/status", "web"),
        ("GET POST", r"/api/links", "web"),
        ("PUT DELETE", r"/api/links/[^/]+", "web"),
        ("POST", r"/api/links/[^/]+/(up|down)", "web"),
        ("PUT", r"/api/links/[^/]+/capture", "web"),
        ("GET", r"/api/recordings", "web"),
        ("GET PATCH DELETE", r"/api/recordings/[^/]+", "web"),
        ("GET", r"/api/recordings/[^/]+/(report|frames)", "web"),
        ("GET", r"/api/recordings/[^/]+/files/[^/]+", "web"),
        ("POST", r"/api/recordings/prune", "web"),
        ("GET POST", r"/api/clips", "web"),  # storing or hearing a clip sends nothing
        ("POST", r"/api/clips/from-recording", "web"),
        ("GET", r"/api/clips/[^/]+/preview\.wav", "web"),
        ("POST", r"/api/compare", "web"),  # reads and compares; sends nothing
        ("POST", r"/api/token/rotate", "web"),
        ("GET", r"/api/pair", "web"),
        ("GET", r"/api/pair\.svg", "web"),
        ("GET", r"/api/tls", "web"),
        ("GET", r"/api/tls/ca\.(pem|crt)", "web"),
        ("GET", r"/api/events", "web"),
        ("GET", r"/api/ws", "web"),
        ("POST", r"/api/tx/(disarm|stop)", "web"),
        ("GET PUT", r"/api/settings", "web"),  # a change is refused while armed or sending
        ("PUT", r"/api/echo", "web"),  # the route lets only {"enabled": false} through without transmit
        ("POST", r"/api/tx/arm", "transmit"),
        ("POST", r"/api/sends", "transmit"),
    )
)
_PUBLIC_ORIGIN_GETS = {"/api/events"}  # reads that also need the public Origin
PUBLIC_REFUSALS = {
    "public_route": "not available through the public URL",
    "public_transmit": "arming and sending are off for the public URL (http.public_allow_transmit)",
    "public_bearer": "the agent token works on loopback and the LAN only, not through the public URL",
}


def public_refusal(code: str, words: str | None = None) -> JSONResponse:
    """403 with ``"refusal": code`` (one of ``PUBLIC_REFUSALS``)."""
    return JSONResponse({"error": words or PUBLIC_REFUSALS[code], "refusal": code}, status_code=403)


def public_route_kind(method: str, path: str) -> str | None:
    """The ``PUBLIC_ROUTES`` kind of a request, or None when the public URL does not serve it."""
    for methods, pattern, kind in PUBLIC_ROUTES:
        if method in methods and pattern.fullmatch(path):
            return kind
    return None


def _matches(value: str | None, expected: str) -> bool:
    return value is not None and hmac.compare_digest(value.encode("utf-8"), expected.encode("ascii"))


class AuthMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        bind: str,
        tokens: TokenSource,
        port: int | None = None,
        public_url: str | None = None,
        public_transmit: bool = False,
        script_hash: str | None = None,
        auth: HttpAuth | None = None,
        verifier: AccessVerifier | None = None,
    ):
        """``port``, when given, is the listening port: a Host header must carry it or no port at all. ``public_url``
        is normalised (``config.normalise_public_url``). ``script_hash`` (``'sha256-...'``) is the page's inline import
        map, added to the CSP's ``script-src``. ``auth`` is ``config.http_auth``; ``verifier`` checks Cloudflare
        Access tokens in ``cloudflare`` mode (made from ``auth`` when not given; tests pass one with fake keys)."""
        self.app = app
        self.auth = auth or HttpAuth()
        if self.auth.mode == "cloudflare" and verifier is None:
            if not (self.auth.team and self.auth.aud):
                raise ValueError("cloudflare mode needs a team and an AUD tag")
            verifier = AccessVerifier(self.auth.team, self.auth.aud)
        self.verifier = verifier
        self.security_headers = dict(SECURITY_HEADERS)
        if script_hash is not None:
            policy = SECURITY_HEADERS["Content-Security-Policy"]
            self.security_headers["Content-Security-Policy"] = policy.replace(
                "script-src 'self';", f"script-src 'self' {script_hash};"
            )
        hosts = "|".join(re.escape(host) for host in {authority_host(bind), "localhost", "127.0.0.1"})
        ports = "[0-9]{1,5}" if port is None else str(int(port))
        self.host_pattern = re.compile(rf"(?:{hosts})(?::{ports})?", re.ASCII | re.IGNORECASE)
        self.tokens = tokens
        self.public_url = public_url
        self.public_transmit = public_transmit
        self.public_pattern = None
        if public_url is not None:
            parts = urlsplit(public_url)
            self.public_origin = f"https://{parts.netloc}"
            self.public_base = f"{self.public_origin}{parts.path.rstrip('/')}"
            self.cookie_path = parts.path  # normalised: always ends with "/"
            default_port = "" if parts.port else "(?::443)?"
            self.public_pattern = re.compile(re.escape(parts.netloc) + default_port, re.ASCII | re.IGNORECASE)

    def _is_public_host(self, host: str) -> bool:
        return self.public_pattern is not None and self.public_pattern.fullmatch(host) is not None

    def _is_public(self, request: HTTPConnection) -> bool:
        """The public Host, or (with a public URL set) any proxy header: a proxy that forgot Host sends the listener's."""
        if self.public_pattern is None:
            return False
        hosts = request.headers.getlist("host")
        if len(hosts) == 1 and self._is_public_host(hosts[0]):
            return True
        return any(name in request.headers for name in _PROXY_HEADERS)

    def _public_location(self, location: str, host: str) -> str:
        """A redirect the app built from the request (``http://<Host>/...``) as the same place on the public URL."""
        parts = urlsplit(location)
        if parts.netloc.lower() != host.lower():
            return location
        return self.public_base + parts.path + (f"?{parts.query}" if parts.query else "")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request = HTTPConnection(scope)
        host = request.headers.get("host", "")
        public = self._is_public(request)

        async def send_with_headers(message: Message) -> None:
            if message["type"] in ("http.response.start", "websocket.http.response.start", "websocket.accept"):
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in _SECURITY_NAMES]
                if public:
                    headers = [
                        (k, self._public_location(v.decode("latin-1"), host).encode("latin-1"))
                        if k.lower() == b"location"
                        else (k, v)
                        for k, v in headers
                    ]
                headers.extend((key.lower().encode(), value.encode()) for key, value in self.security_headers.items())
                message = {**message, "headers": headers}
            await send(message)

        response = await self._check(request)
        if response is None:
            await self.app(scope, receive, send_with_headers)
        elif scope["type"] == "http":
            await response(scope, receive, send_with_headers)
        elif "websocket.http.response" in scope.get("extensions", {}):
            await send_with_headers(
                {
                    "type": "websocket.http.response.start",
                    "status": response.status_code,
                    "headers": response.raw_headers,
                }
            )
            await send({"type": "websocket.http.response.body", "body": response.body})
        else:
            await send({"type": "websocket.close", "code": 1008})

    async def _check(self, request: HTTPConnection) -> Response | None:
        hosts = request.headers.getlist("host")
        host = hosts[0] if len(hosts) == 1 else ""
        if not (self._is_public_host(host) or self.host_pattern.fullmatch(host)):
            return JSONResponse({"error": "Invalid Host"}, status_code=400)
        public = self._is_public(request)
        request.state.m17bench_public = public

        method = request.scope.get("method")  # None for a WebSocket
        if method == "OPTIONS" and "access-control-request-method" in request.headers:
            return JSONResponse({"error": "CORS preflights are not allowed"}, status_code=403)

        try:
            token = self.tokens.current()
        except (SecretError, OSError):
            return JSONResponse({"error": "Could not read the pairing secret. Check it with m17bench token."}, 503)

        cookie = cookie_for(token)
        path = request.scope["path"]
        mode = self.auth.mode
        if method == "GET" and "t" in request.query_params:
            if public and path != "/":
                return public_refusal("public_route")
            if public and mode != "token":
                return public_refusal("public_bearer")  # no pairing there: the gateway signs the browser in
            supplied = request.query_params.getlist("t")
            if len(supplied) != 1 or not _matches(supplied[0], token):
                return JSONResponse({"error": _NOT_PAIRED}, status_code=401)
            return self._paired(request, host, cookie, public)

        authorization = request.headers.getlist("authorization")
        if public and authorization:
            return public_refusal("public_bearer")
        if public and mode == "cloudflare":
            assertions = request.headers.getlist(ACCESS_HEADER)
            try:
                await self.verifier.verify(assertions[0] if len(assertions) == 1 else None)
            except AccessDenied:
                return JSONResponse({"error": _ACCESS_DENIED, "auth": "cloudflare"}, status_code=401)
            except KeysUnavailable:
                return JSONResponse({"error": _KEYS_UNAVAILABLE}, status_code=503)
        if method == "GET" and public_route_kind(method, path) == "static":
            return None  # the page and its files: no data, no cookie needed (never a WebSocket: method is None)
        if not public and len(authorization) == 1:
            scheme, _, credential = authorization[0].partition(" ")
            if scheme.lower() == "bearer" and _matches(credential, token):
                return self._admit(request, token, public)
        signed_in = public and mode != "token"  # Cloudflare Access verified above, or no proof asked for
        if not signed_in and not _matches(request.cookies.get(COOKIE), cookie):
            return JSONResponse({"error": _NOT_PAIRED}, status_code=401)

        websocket = request.scope["type"] == "websocket"
        if method in _WRITE_METHODS or websocket or (public and method == "GET" and path in _PUBLIC_ORIGIN_GETS):
            origins = request.headers.getlist("origin")
            accepted = {self.public_origin} if public else {f"http://{host.lower()}", f"https://{host.lower()}"}
            if len(origins) != 1 or origins[0].lower() not in accepted:
                return JSONResponse({"error": "Origin must match Host"}, status_code=403)
        return self._admit(request, token, public)

    def _paired(self, request: HTTPConnection, host: str, cookie: str, public: bool) -> Response:
        """The page a good ``?t=`` gets: the cookie, and a meta refresh to the same place without ``t``."""
        raw_path = request.scope.get("raw_path")
        path = quote_from_bytes(raw_path, safe="/%") if raw_path else quote(request.scope["path"], safe="/")
        query = urlencode([(key, value) for key, value in request.query_params.multi_items() if key != "t"])
        base = self.public_base if public else f"{request.scope['scheme']}://{host}"
        location = f"{base}{path}" + (f"?{query}" if query else "")
        destination = escape(location)
        response = HTMLResponse(
            '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Paired</title>'
            f'<meta http-equiv="refresh" content="0;url={destination}"></head>'
            f'<body><a href="{destination}">Paired. Continue</a></body></html>',
            headers={"Cache-Control": "no-store"},
        )
        response.set_cookie(
            COOKIE,
            cookie,
            httponly=True,
            samesite="strict",
            path=self.cookie_path if public else "/",
            max_age=int(self.auth.cookie_days * 86400),
            secure=public or request.scope["scheme"] == "https",
        )
        return response

    def _admit(self, request: HTTPConnection, token: str, public: bool) -> Response | None:
        """The last check, for a request that has proved who it is: a public one must be on ``PUBLIC_ROUTES``."""
        if public:
            kind = public_route_kind(request.scope.get("method") or "GET", request.scope["path"])
            if kind is None:
                return public_refusal("public_route")
            if kind == "transmit" and not self.public_transmit:
                return public_refusal("public_transmit")
        request.state.m17bench_token = token
        return None
