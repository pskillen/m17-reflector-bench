"""What the owner's reverse proxy does, in the test: a path prefix stripped, proxy headers added, HTTPS in front.

``PrefixShim`` wraps the bench's ASGI app and answers only paths under its prefix (``/m17/``), as nginx with
``location /m17/ { proxy_pass http://127.0.0.1:<port>/; }`` would: it strips the prefix from ``path`` and ``raw_path``
and adds ``X-Forwarded-For`` and ``X-Forwarded-Proto: https``. The Host the browser sent is passed on unchanged.
``self_signed`` makes a throwaway certificate for the made-up public name, so the shim can be served over HTTPS.
"""

from __future__ import annotations

import datetime
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.types import ASGIApp, Receive, Scope, Send

PUBLIC_HOST = "m17.example.test"  # made up; the browser maps it to 127.0.0.1, nothing resolves it
PREFIX = "/m17"


class PrefixShim:
    def __init__(
        self, app: ASGIApp, prefix: str = PREFIX, *, client: str = "127.0.0.1", add: dict[str, str] | None = None
    ) -> None:
        """``prefix`` without a trailing slash; ``client`` goes in ``X-Forwarded-For``. ``add`` is headers put on every
        request, as Cloudflare Access adds ``Cf-Access-Jwt-Assertion``."""
        self.app = app
        self.add = [(k.lower().encode(), v.encode()) for k, v in (add or {}).items()]
        self.prefix = prefix.rstrip("/")
        self.client = client

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path: str = scope["path"]
        if not path.startswith(self.prefix + "/"):
            await self._not_found(scope, receive, send)
            return
        raw_path: bytes = scope.get("raw_path") or path.encode()
        prefix = self.prefix.encode()
        headers = [(k, v) for k, v in scope["headers"] if k.lower() not in (b"x-forwarded-for", b"x-forwarded-proto")]
        headers += [(b"x-forwarded-for", self.client.encode()), (b"x-forwarded-proto", b"https"), *self.add]
        inner = {
            **scope,
            "path": path[len(self.prefix) :],
            "raw_path": raw_path[len(prefix) :] if raw_path.startswith(prefix + b"/") else raw_path,
            "headers": headers,
        }
        await self.app(inner, receive, send)

    async def _not_found(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b"not under the proxy's prefix"
        headers = [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode())]
        await send({"type": "http.response.start", "status": 404, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def self_signed(name: str, folder: Path) -> tuple[Path, Path]:
    """A one-day self-signed certificate for ``name``: ``(cert.pem, key.pem)`` in ``folder``."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    folder.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = folder / "proxy-cert.pem", folder / "proxy-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return cert_path, key_path
