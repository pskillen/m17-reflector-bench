"""A small synchronous client for the daemon's HTTP API, found through ``<data>/daemon.json`` and ``<data>/secret``."""

from __future__ import annotations

import json
import ssl
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx

from m17bench.secret import SecretError, TokenSource
from m17bench.server.runtime import authority_host, live_daemon

NOT_RUNNING = "the daemon is not running: start it with `m17bench serve`"
TIMEOUT_S = 10.0


class DaemonNotRunning(RuntimeError):
    """There is no ``daemon.json``, or the process it names is gone."""

    def __init__(self, message: str = NOT_RUNNING) -> None:
        super().__init__(message)


class ApiError(RuntimeError):
    """The daemon answered with an error, or could not be reached. ``status`` is the HTTP status (0: no answer);
    ``refusal`` is the transmit guard's refusal code when the daemon refused to arm or send (409)."""

    def __init__(self, message: str, status: int = 0, refusal: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.refusal = refusal


class ApiClient:
    """Bearer-token client. Over HTTPS (``tls``) it trusts only the bench's CA certificate ``ca``."""

    def __init__(self, host: str, port: int, token: str, *, tls: bool = False, ca: Path | None = None) -> None:
        self.host, self.port, self.tls, self.ca = host, port, tls, ca
        if tls and ca is None:
            raise ValueError("an HTTPS client needs the bench's CA certificate")
        authority = f"{authority_host(host)}:{port}"
        self.base = f"{'https' if tls else 'http'}://{authority}"
        self._headers = {"Host": authority, "Authorization": f"Bearer {token}"}

    @classmethod
    def from_data_dir(cls, data_dir: Path) -> ApiClient:
        """The client for the daemon serving ``data_dir``. ``DaemonNotRunning`` when there is none."""
        state = live_daemon(Path(data_dir))
        if state is None:
            raise DaemonNotRunning()
        try:
            token = TokenSource(Path(data_dir)).current()
        except SecretError as exc:
            raise ApiError(str(exc)) from None
        tls = bool(state.get("tls"))
        ca = Path(state["ca"]) if isinstance(state.get("ca"), str) else Path(data_dir) / "tls" / "ca.pem"
        return cls(state["host"], state["port"], token, tls=tls, ca=ca if tls else None)

    def _verify(self) -> ssl.SSLContext | bool:
        if not self.tls:
            return True
        try:
            return ssl.create_default_context(cafile=str(self.ca))
        except (OSError, ssl.SSLError) as exc:
            raise ApiError(f"could not load the bench's CA certificate {self.ca}: {exc}") from None

    def _client(self, timeout: httpx.Timeout | float = TIMEOUT_S) -> httpx.Client:
        return httpx.Client(base_url=self.base, headers=self._headers, timeout=timeout, verify=self._verify())

    def request(self, method: str, path: str, *, params: dict | None = None, json_body: Any = None) -> httpx.Response:
        params = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            with self._client() as client:
                resp = client.request(method, path, params=params or None, json=json_body)
        except httpx.HTTPError as exc:
            raise ApiError(f"could not reach the daemon at {self.base}: {exc}") from None
        if resp.status_code >= 400:
            raise ApiError(_error_text(resp), resp.status_code, _refusal(resp))
        return resp

    def _json(self, resp: httpx.Response) -> Any:
        return None if resp.status_code == 204 or not resp.content else resp.json()

    def get(self, path: str, **params) -> Any:
        return self._json(self.request("GET", path, params=params))

    def post(self, path: str, body: Any = None) -> Any:
        return self._json(self.request("POST", path, json_body=body))

    def put(self, path: str, body: Any = None) -> Any:
        return self._json(self.request("PUT", path, json_body=body))

    def patch(self, path: str, body: Any = None) -> Any:
        return self._json(self.request("PATCH", path, json_body=body))

    def delete(self, path: str) -> Any:
        return self._json(self.request("DELETE", path))

    def download(self, path: str) -> bytes:
        return self.request("GET", path).content

    def events(
        self,
        types: set[str] | None = None,
        *,
        read_timeout: float | None = None,
        on_subscribed: Callable[[], None] | None = None,
    ) -> Iterator[dict]:
        """Events from ``/api/events`` as dicts, until the daemon ends the stream.

        ``read_timeout`` bounds each wait for a line (the daemon sends a keep-alive every 15 s); when it passes,
        ``TimeoutError`` is raised. ``on_subscribed`` is called once the daemon has registered the subscription.
        """
        params = {"types": ",".join(sorted(types))} if types else None
        timeout = httpx.Timeout(TIMEOUT_S, read=read_timeout)
        try:
            with self._client(timeout) as client, client.stream("GET", "/api/events", params=params) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    raise ApiError(_error_text(resp), resp.status_code)
                for line in resp.iter_lines():
                    if line.startswith(": subscribed"):
                        if on_subscribed is not None:
                            on_subscribed()
                    elif line.startswith("data:"):
                        yield json.loads(line[5:].strip())
        except httpx.ReadTimeout:
            raise TimeoutError("no event in time") from None
        except httpx.HTTPError as exc:
            raise ApiError(f"could not reach the daemon at {self.base}: {exc}") from None


def _refusal(resp: httpx.Response) -> str | None:
    try:
        code = resp.json().get("refusal")
    except (ValueError, AttributeError):
        return None
    return code if isinstance(code, str) else None


def _error_text(resp: httpx.Response) -> str:
    try:
        message = resp.json().get("error")
    except (ValueError, AttributeError):
        message = None
    return message or f"the daemon answered {resp.status_code}"
