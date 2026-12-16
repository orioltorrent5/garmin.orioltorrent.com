"""Key resolution, bearer-token lifecycle and client construction.

Garmin's Personal API never accepts the API key directly: the key is exchanged
for a 24-hour OAuth2 bearer token, and there are no refresh tokens. The official
SDK caches that token on disk and reuses it while more than an hour remains, so
restarting this server does not re-authenticate against Garmin every time.
"""

from __future__ import annotations

import threading
from typing import Callable, TypeVar

from garmin_personal_api import (
    GarminPersonalApiClient,
    PersonalApiAuthenticator,
    resolve_api_key,
)
from garmin_personal_api.errors import HttpError

T = TypeVar("T")

SETUP_HINT = (
    "No Garmin Personal API key found. To get one:\n"
    "  1. Open https://connect.garmin.com/app/settings/personalApiToken\n"
    "  2. Press Create Key, accept the terms and pick an expiry "
    "(30/90/180 days or 1 year).\n"
    "  3. Copy the key -- Garmin displays it exactly once.\n"
    "  4. Either set GARMIN_PERSONAL_API_KEY in this server's environment, or "
    "save the key to ~/.config/garmin/connect-personal-api-key"
)


class GarminAuthError(RuntimeError):
    """The Personal API key is missing, malformed or rejected by Garmin."""


def _clean_key(api_key: str) -> str:
    """Strip whatever an editor wrapped around the key before Garmin sees it.

    Saving the key on Windows very easily leaves a UTF-8 byte-order mark on the
    front: PowerShell 5.1 writes one for `Set-Content -Encoding utf8`, and
    Notepad adds one too. The BOM then rides along inside the Authorization
    header, which is latin-1, and the request dies on an encoding error that
    says nothing about the real cause. Trailing newlines are just as easy to
    introduce and just as invisible, so both go.
    """
    cleaned = api_key.strip().lstrip("\ufeff").strip()
    if not cleaned:
        raise GarminAuthError(SETUP_HINT)
    return cleaned


class GarminSession:
    """Owns the authenticated client and re-authenticates on an expired token.

    A single bearer token is shared by every tool call. On HTTP 401 the token is
    assumed stale, swapped for a fresh one, and the call is retried exactly once
    so a server left running past the 24-hour mark recovers on its own.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._authenticator: PersonalApiAuthenticator | None = None
        self._client: GarminPersonalApiClient | None = None

    def _build_client(self, *, force_refresh: bool) -> GarminPersonalApiClient:
        """Resolve the key, mint a token and (re)point the client at it."""
        try:
            api_key = _clean_key(resolve_api_key())
        except GarminAuthError:
            raise
        except Exception as exc:  # missing file, blank env var, unreadable path
            raise GarminAuthError(SETUP_HINT) from exc

        if self._authenticator is None:
            self._authenticator = PersonalApiAuthenticator()

        try:
            token = self._authenticator.obtain_token(
                api_key, force_refresh=force_refresh
            )
        except HttpError as exc:
            if exc.status_code in (401, 403):
                raise GarminAuthError(
                    f"Garmin rejected the Personal API key (HTTP {exc.status_code}). "
                    "It has most likely expired or been deleted. Check its status at "
                    "https://connect.garmin.com/app/settings/personalApiToken"
                ) from exc
            raise

        if self._client is None:
            self._client = GarminPersonalApiClient(token.access_token)
        else:
            self._client.update_bearer_token(token.access_token)
        return self._client

    def execute(self, operation: Callable[[GarminPersonalApiClient], T]) -> T:
        """Run `operation` against the client, retrying once on an expired token."""
        with self._lock:
            client = self._client
            if client is None:
                client = self._build_client(force_refresh=False)

        try:
            return operation(client)
        except HttpError as exc:
            if exc.status_code != 401:
                raise

        # The token was rejected mid-session: mint a new one and retry once.
        with self._lock:
            client = self._build_client(force_refresh=True)
        return operation(client)

    def close(self) -> None:
        """Release the HTTP sessions held by the client and authenticator."""
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None
            if self._authenticator is not None:
                self._authenticator.close()
                self._authenticator = None
