"""Cloudflare Access sign-in for the public URL (``http.auth: "cloudflare"``).

Cloudflare Access adds a signed JWT, ``Cf-Access-Jwt-Assertion``, to every request that passed its login. A public
request is admitted when that token verifies: RS256 against the team's published keys
(``https://<team>.cloudflareaccess.com/cdn-cgi/access/certs``), issued by ``https://<team>.cloudflareaccess.com``, for
the configured application audience (AUD tag), and inside its ``nbf``/``exp`` window.

The keys are cached and fetched again when a token names a key id the cache does not have, at most once a minute (a
failed fetch is retried sooner). Tests inject ``fetch_keys`` so nothing reaches Cloudflare.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import jwt

log = logging.getLogger(__name__)

HEADER = "cf-access-jwt-assertion"
LEEWAY_S = 30
REFETCH_S = 60.0  # at most one fetch a minute after a good one
RETRY_S = 5.0  # sooner after a failed one, so a passing network fault does not lock the owner out for a minute
_WARNED_MAX = 16

KeyFetcher = Callable[[str], Awaitable[Any]]


class AccessDenied(Exception):
    """The request carries no valid Cloudflare Access token (401)."""


class KeysUnavailable(Exception):
    """The team's keys could not be fetched (503)."""


async def fetch_certs(url: str) -> Any:
    """The JSON at ``url`` (the team's certs endpoint)."""
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()


class AccessVerifier:
    def __init__(
        self,
        team: str,
        aud: str,
        *,
        fetch_keys: KeyFetcher | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``team`` is the bare team name (``config.normalise_team``), ``aud`` the Access application's AUD tag."""
        self.issuer = f"https://{team}.cloudflareaccess.com"
        self.certs_url = f"{self.issuer}/cdn-cgi/access/certs"
        self.aud = aud
        self._fetch = fetch_keys or fetch_certs
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._next_fetch = float("-inf")
        self._lock = asyncio.Lock()
        self._warned: set[str] = set()

    async def _refresh(self) -> None:
        """Fetch the keys if the rate limit allows. Raises ``KeysUnavailable`` when a fetch is due and fails."""
        async with self._lock:
            now = self._clock()
            if now < self._next_fetch:
                return
            try:
                raw = await self._fetch(self.certs_url)
                keys = {
                    key.key_id: key
                    for key in jwt.PyJWKSet.from_dict(raw).keys
                    if key.key_id and key.algorithm_name == "RS256"
                }
            except Exception as exc:  # noqa: BLE001 - any failure to fetch or read the key set is the same to the caller
                self._next_fetch = now + RETRY_S
                log.warning("could not fetch Cloudflare Access keys from %s: %s", self.certs_url, type(exc).__name__)
                raise KeysUnavailable from None
            self._keys = keys
            self._next_fetch = now + REFETCH_S

    async def verify(self, token: str | None) -> dict:
        """The token's claims, when it is valid. Raises ``AccessDenied`` or ``KeysUnavailable``."""
        if not token:
            raise AccessDenied
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AccessDenied from None
        kid = header.get("kid")
        if not isinstance(kid, str) or header.get("alg") != "RS256":
            raise AccessDenied
        if kid not in self._keys:
            await self._refresh()
            if kid not in self._keys:
                raise AccessDenied
        try:
            claims = jwt.decode(
                token,
                self._keys[kid].key,
                algorithms=["RS256"],
                issuer=self.issuer,
                leeway=LEEWAY_S,
                options={"require": ["exp", "iss", "aud"], "verify_aud": False},
            )
        except jwt.PyJWTError:
            raise AccessDenied from None
        audiences = claims.get("aud")
        audiences = [audiences] if isinstance(audiences, str) else audiences
        if not isinstance(audiences, list) or self.aud not in audiences:
            self._warn_audience(audiences)
            raise AccessDenied
        return claims

    def _warn_audience(self, audiences: Any) -> None:
        """Once per audience: a signed token from this team for another Access application. The AUD tag is not a
        secret, and naming it lets the owner copy the right one into ``http.cloudflare.aud``."""
        carried = ", ".join(str(a) for a in audiences) if isinstance(audiences, list) else repr(audiences)
        if carried in self._warned or len(self._warned) >= _WARNED_MAX:
            return
        self._warned.add(carried)
        log.warning(
            "a Cloudflare Access token from %s was for audience %s, not http.cloudflare.aud: if that is this "
            "application's AUD tag, put it in the config",
            self.issuer,
            carried,
        )
