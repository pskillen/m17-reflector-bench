"""Token auth for the API: an exact Host check, ``?t=`` pairing that sets an HMAC cookie, Bearer tokens for scripts,
Origin matching Host on writes and WebSockets, and the security headers.

Lifted from the owner's mm9pdy-sdr-workbench (``workbench/server/auth.py``, commit b0ceac0), without its import-map
hash and plug-in CSP.
"""

import hmac
import re
from html import escape
from urllib.parse import quote, quote_from_bytes, urlencode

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


def _matches(value: str | None, expected: str) -> bool:
    return value is not None and hmac.compare_digest(value.encode("utf-8"), expected.encode("ascii"))


class AuthMiddleware:
    def __init__(self, app: ASGIApp, *, bind: str, tokens: TokenSource, port: int | None = None):
        """``port``, when given, is the listening port: a Host header must carry it or no port at all."""
        self.app = app
        hosts = "|".join(re.escape(host) for host in {authority_host(bind), "localhost", "127.0.0.1"})
        ports = "[0-9]{1,5}" if port is None else str(int(port))
        self.host_pattern = re.compile(rf"(?:{hosts})(?::{ports})?", re.ASCII | re.IGNORECASE)
        self.tokens = tokens

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] in ("http.response.start", "websocket.http.response.start", "websocket.accept"):
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in _SECURITY_NAMES]
                headers.extend((key.lower().encode(), value.encode()) for key, value in SECURITY_HEADERS.items())
                message = {**message, "headers": headers}
            await send(message)

        response = self._check(HTTPConnection(scope))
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
        if not self.host_pattern.fullmatch(host):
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
            location = f"{request.scope['scheme']}://{host}{path}" + (f"?{query}" if query else "")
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
                path="/",
                secure=request.scope["scheme"] == "https",
            )
            return response

        authorization = request.headers.getlist("authorization")
        if len(authorization) == 1:
            scheme, _, credential = authorization[0].partition(" ")
            if scheme.lower() == "bearer" and _matches(credential, token):
                request.state.m17bench_token = token
                return None
        if not _matches(request.cookies.get(COOKIE), cookie):
            return JSONResponse({"error": _NOT_PAIRED}, status_code=401)

        if method in _WRITE_METHODS or request.scope["type"] == "websocket":
            origins = request.headers.getlist("origin")
            accepted = {f"http://{host.lower()}", f"https://{host.lower()}"}
            if len(origins) != 1 or origins[0].lower() not in accepted:
                return JSONResponse({"error": "Origin must match Host"}, status_code=403)
        request.state.m17bench_token = token
        return None
