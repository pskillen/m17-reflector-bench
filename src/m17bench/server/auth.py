"""Token auth for the API: an exact Host check, ``?t=`` pairing that sets an HMAC cookie, Bearer tokens for scripts,
Origin matching Host on writes and WebSockets, and the security headers.

Lifted from the owner's mm9pdy-sdr-workbench (``workbench/server/auth.py``, commit b0ceac0), without its import-map
hash and plug-in CSP.

``public_url`` (config ``http.public_url``) adds one more accepted Host: the name a reverse proxy publishes the bench
under. There the pairing redirect and the app's own redirects use the public URL, the cookie is Secure and scoped to its
path, and the only Origin accepted is its own. Unless ``public_transmit``, such a request, or any that carries a proxy's
headers, is "restricted": of the writes only those in ``_RESTRICTED_WRITES`` get through, so a new route is refused
until it is named there. Routes whose answer depends on the body or the transmit state check ``restricted`` themselves.
"""

import hmac
import re
from html import escape
from urllib.parse import quote, quote_from_bytes, urlencode, urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from m17bench.secret import SecretError, TokenSource, cookie_for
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
COOKIE = "mb"
_NOT_PAIRED = "Not paired: open the pairing link from `m17bench pair`"
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_PROXY_HEADERS = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "cf-connecting-ip",
    "cf-ray",
)
# The writes a restricted request may make: stopping, links, capture, recordings, the token. Never arming or sending.
_RESTRICTED_WRITES = tuple(
    (frozenset(methods.split()), re.compile(path))
    for methods, path in (
        ("POST", r"/api/tx/(disarm|stop)"),
        ("PUT", r"/api/echo"),  # the route lets only {"enabled": false} through
        ("POST", r"/api/links"),
        ("PUT DELETE", r"/api/links/[^/]+"),
        ("POST", r"/api/links/[^/]+/(up|down)"),
        ("PUT", r"/api/links/[^/]+/capture"),
        ("POST", r"/api/recordings/prune"),
        ("PATCH DELETE", r"/api/recordings/[^/]+"),
        ("POST", r"/api/token/rotate"),
    )
)
PUBLIC_REFUSAL = "public_host"


def public_refusal(
    words: str = "arming and sending are off for requests through the public URL (http.public_allow_transmit)",
) -> JSONResponse:
    return JSONResponse({"error": f"refused: {words}", "refusal": PUBLIC_REFUSAL}, status_code=403)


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
    ):
        """``port``, when given, is the listening port: a Host header must carry it or no port at all. ``public_url``
        is normalised (``config.normalise_public_url``)."""
        self.app = app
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
            self.cookie_path = parts.path.rstrip("/") or "/"
            default_port = "" if parts.port else "(?::443)?"
            self.public_pattern = re.compile(re.escape(parts.netloc) + default_port, re.ASCII | re.IGNORECASE)

    def _is_public(self, host: str) -> bool:
        return self.public_pattern is not None and self.public_pattern.fullmatch(host) is not None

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
        public = self._is_public(host)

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
                headers.extend((key.lower().encode(), value.encode()) for key, value in SECURITY_HEADERS.items())
                message = {**message, "headers": headers}
            await send(message)

        response = self._check(request)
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

    def _check(self, request: HTTPConnection) -> Response | None:
        hosts = request.headers.getlist("host")
        host = hosts[0] if len(hosts) == 1 else ""
        public = self._is_public(host)
        if not (public or self.host_pattern.fullmatch(host)):
            return JSONResponse({"error": "Invalid Host"}, status_code=400)

        method = request.scope.get("method")
        if method == "OPTIONS" and "access-control-request-method" in request.headers:
            return JSONResponse({"error": "CORS preflights are not allowed"}, status_code=403)

        try:
            token = self.tokens.current()
        except (SecretError, OSError):
            return JSONResponse({"error": "Could not read the pairing secret. Check it with m17bench token."}, 503)

        cookie = cookie_for(token)
        if method == "GET" and "t" in request.query_params:
            supplied = request.query_params.getlist("t")
            if len(supplied) != 1 or not _matches(supplied[0], token):
                return JSONResponse({"error": _NOT_PAIRED}, status_code=401)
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
                secure=public or request.scope["scheme"] == "https",
            )
            return response

        # A proxy that forgot to set Host sends the listener's own, so its headers restrict a request too.
        restricted = (
            self.public_url is not None
            and not self.public_transmit
            and (public or any(name in request.headers for name in _PROXY_HEADERS))
        )

        authorization = request.headers.getlist("authorization")
        if len(authorization) == 1:
            scheme, _, credential = authorization[0].partition(" ")
            if scheme.lower() == "bearer" and _matches(credential, token):
                return self._admit(request, token, restricted)
        if not _matches(request.cookies.get(COOKIE), cookie):
            return JSONResponse({"error": _NOT_PAIRED}, status_code=401)

        if method in _WRITE_METHODS or request.scope["type"] == "websocket":
            origins = request.headers.getlist("origin")
            accepted = {self.public_origin} if public else {f"http://{host.lower()}", f"https://{host.lower()}"}
            if len(origins) != 1 or origins[0].lower() not in accepted:
                return JSONResponse({"error": "Origin must match Host"}, status_code=403)
        return self._admit(request, token, restricted)

    def _admit(self, request: HTTPConnection, token: str, restricted: bool) -> Response | None:
        """The last check, for a request that has proved who it is."""
        method = request.scope.get("method")  # None for a WebSocket
        if restricted and method is not None and method not in _READ_METHODS:
            path = request.scope["path"]
            if not any(method in methods and pattern.fullmatch(path) for methods, pattern in _RESTRICTED_WRITES):
                return public_refusal()
        request.state.m17bench_token = token
        request.state.m17bench_restricted = restricted
        return None
