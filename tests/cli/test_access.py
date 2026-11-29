"""``m17bench token``, ``pair`` and ``tls``, and the pairing and CA routes, against a daemon on 127.0.0.1 port 0."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from cli._daemon_helpers import RunningDaemon
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from m17bench import tls
from m17bench.cli import main
from m17bench.cli.apiclient import ApiClient, ApiError


@pytest.fixture(autouse=True)
def no_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("M17BENCH_C2FX_CLI", raising=False)


def _run(capsys: pytest.CaptureFixture, *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_token_prints_and_rotates_and_the_old_bearer_is_refused(tmp_path: Path, capsys) -> None:
    bench = RunningDaemon(tmp_path).start()
    try:
        code, out, _ = _run(capsys, *bench.argv("token"))
        old = out.strip()
        assert code == 0 and old == (bench.data / "secret").read_text().strip()
        client = ApiClient.from_data_dir(bench.data)
        assert client.get("/api/status")

        code, out, _ = _run(capsys, *bench.argv("token", "--rotate", "--yes"))
        new = out.strip()
        assert code == 0 and new != old and len(new) == 32
        with pytest.raises(ApiError) as caught:
            client.get("/api/status")
        assert caught.value.status == 401
        assert ApiClient.from_data_dir(bench.data).get("/api/status")
    finally:
        bench.stop()


def test_pair_json_svg_and_the_rotate_route(tmp_path: Path, capsys) -> None:
    bench = RunningDaemon(tmp_path).start()
    try:
        code, out, err = _run(capsys, *bench.argv("pair", "--json"))
        assert code == 0
        paired = json.loads(out)
        token = (bench.data / "secret").read_text().strip()
        assert paired["url"].startswith("http://127.0.0.1:") and paired["url"].endswith(f"/?t={token}")
        assert paired["tls"] is False and "LAN is off" in err

        client = ApiClient.from_data_dir(bench.data)
        assert client.get("/api/pair") == {"url": paired["url"]}
        resp = client.request("GET", "/api/pair.svg")
        assert resp.headers["content-type"] == "image/svg+xml" and b"<svg" in resp.content
        assert client.get("/api/tls") == {"on": False, "fingerprint": None, "not_after": None}
        with pytest.raises(ApiError) as caught:
            client.download("/api/tls/ca.pem")
        assert caught.value.status == 404

        assert client.post("/api/token/rotate") is None
        assert (bench.data / "secret").read_text().strip() != token
        with pytest.raises(ApiError) as caught:
            client.get("/api/status")
        assert caught.value.status == 401
    finally:
        bench.stop()


def test_pair_and_tls_routes_need_auth(tmp_path: Path) -> None:
    bench = RunningDaemon(tmp_path).start()
    try:
        port = json.loads((bench.data / "daemon.json").read_text())["port"]
        for path in ("/api/pair", "/api/pair.svg", "/api/tls", "/api/tls/ca.pem", "/api/tls/ca.crt"):
            assert httpx.get(f"http://127.0.0.1:{port}{path}").status_code == 401, path
        assert httpx.post(f"http://127.0.0.1:{port}/api/token/rotate").status_code == 401
    finally:
        bench.stop()


def test_ca_routes_over_https(tmp_path: Path) -> None:
    bench = RunningDaemon(tmp_path, serve_args=("--tls",)).start()
    try:
        client = ApiClient.from_data_dir(bench.data)
        pem = (bench.data / "tls" / "ca.pem").read_bytes()
        assert client.get("/api/tls") == {
            "on": True,
            "fingerprint": tls.fingerprint(pem),
            "not_after": tls.not_after(pem),
        }
        assert client.download("/api/tls/ca.pem") == pem
        der = client.download("/api/tls/ca.crt")
        assert x509.load_der_x509_certificate(der).fingerprint(hashes.SHA256()).hex(":").upper() == tls.fingerprint(pem)
        assert client.get("/api/pair")["url"].startswith("https://127.0.0.1:")
    finally:
        bench.stop()


def test_tls_commands(tmp_path: Path, capsys) -> None:
    data = tmp_path / "data"
    base = ["--config", str(tmp_path / "none.json"), "tls"]
    code, _, err = _run(capsys, *base, "show", "--data", str(data))
    assert code == 2 and "tls setup" in err

    code, out, _ = _run(capsys, *base, "setup", "--data", str(data))
    assert code == 0 and "SHA-256:" in out and "127.0.0.1" in out

    code, out, _ = _run(capsys, *base, "ca", "--json", "--data", str(data))
    shown = json.loads(out)
    assert code == 0 and shown["fingerprint"] == tls.fingerprint(Path(shown["path"]).read_bytes())
    assert shown["server"]["names"] == ["127.0.0.1", "localhost"]

    target = tmp_path / "ca.crt"
    code, _, _ = _run(capsys, *base, "ca", "-o", str(target), "--der", "--data", str(data))
    assert code == 0
    assert (
        x509.load_der_x509_certificate(target.read_bytes()).fingerprint(hashes.SHA256()).hex(":").upper()
        == shown["fingerprint"]
    )

    code, _, err = _run(capsys, *base, "rotate-ca", "--data", str(data))
    assert code == 2 and "--yes" in err
    code, out, _ = _run(capsys, *base, "rotate-ca", "--yes", "--json", "--data", str(data))
    assert code == 0 and json.loads(out)["fingerprint"] != shown["fingerprint"]

    code, out, _ = _run(capsys, *base, "show", "--json", "--data", str(data))
    assert code == 0 and json.loads(out)["fingerprint"] != shown["fingerprint"]


def test_pair_warns_about_plain_http_on_a_lan_address(tmp_path: Path, capsys) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"http": {"bind": "192.168.1.20", "tls": "off"}}))
    code, out, err = _run(capsys, "--config", str(config), "pair", "--no-qr", "--data", str(tmp_path / "data"))
    assert code == 0 and out.startswith("http://192.168.1.20:")
    assert "warning: plain HTTP on a LAN address sends the token unencrypted" in err
