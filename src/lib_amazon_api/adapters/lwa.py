"""Login with Amazon (LWA): obtain access tokens and keep them until shortly before they expire.

:class:`LwaTokenClient` performs the token request (``POST`` to the LWA endpoint, form-encoded,
either the ``refresh_token`` grant for a selling partner's authorization or the grantless
``client_credentials`` grant with one scope). :class:`LwaTokenProvider` implements
:class:`~lib_amazon_api.application.ports.AccessTokenSource`: it hands out the token it holds
while the token is valid for more than the refresh margin, otherwise one from the shared cache,
otherwise a new one.

No message or log line carries a token or a secret: a refused request is reported with LWA's
``error`` code and ``error_description`` only.
"""

from __future__ import annotations

import threading
import urllib.parse
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING

from ..application.operations import HttpRequest
from ..domain.credentials import AccessToken
from ..domain.errors import ApiError, AuthenticationError, ThrottledError
from .wire import CachedToken, LwaAnswer, parse_or_none

if TYPE_CHECKING:
    from datetime import datetime

    from ..application.ports import Clock, HttpSender, TokenCache
    from ..domain.credentials import LwaGrant

__all__ = [
    "LWA_AUTH_URL",
    "LWA_OPERATION",
    "LwaTokenClient",
    "LwaTokenProvider",
]

#: The Login with Amazon token endpoint (sp-api-facts.md section 1).
LWA_AUTH_URL = "https://api.amazon.com/auth/o2/token"
#: The operation name a timeout, network or server error of a token request carries.
LWA_OPERATION = "lwa-token"
_FORM_HEADERS = {"content-type": "application/x-www-form-urlencoded;charset=UTF-8", "accept": "application/json"}
_HTTP_SERVER_ERROR = 500


def _form(grant: LwaGrant) -> bytes:
    credentials = grant.credentials
    fields = {"client_id": credentials.client_id, "client_secret": credentials.client_secret}
    if grant.scope is not None:
        fields |= {"grant_type": "client_credentials", "scope": grant.scope.value}
    else:
        fields |= {"grant_type": "refresh_token", "refresh_token": credentials.refresh_token or ""}
    return urllib.parse.urlencode(fields).encode("ascii")


def _refusal(status: int, body: bytes) -> Exception:
    # A throttle, a request timeout or a server error says nothing about the credentials: the
    # transport may ask again. Any other refusal is about them.
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        return ThrottledError(operation=LWA_OPERATION, attempts=1)
    if status >= _HTTP_SERVER_ERROR or status == HTTPStatus.REQUEST_TIMEOUT:
        return ApiError(status=status, operation=LWA_OPERATION)
    answer = parse_or_none(LwaAnswer, body)
    parts = (answer.error, answer.error_description) if answer is not None else ()
    reason = ": ".join(part for part in parts if part) or "no error details"
    return AuthenticationError(f"Login with Amazon refused the token request (HTTP {status}): {reason}", status=status, operation=LWA_OPERATION)


class LwaTokenClient:
    """Performs Login with Amazon token requests."""

    def __init__(self, *, sender: HttpSender, url: str = LWA_AUTH_URL) -> None:
        """Create the client.

        Args:
            sender: Sends the request (it owns the deadline).
            url: The token endpoint; tests point it at a local server.
        """
        self._sender = sender
        self._url = url

    def close(self) -> None:
        """Release the sender's pooled connections."""
        self._sender.close()

    def fetch(self, grant: LwaGrant, *, now: datetime) -> AccessToken:
        """Request a new access token.

        Args:
            grant: The credentials and the grant to ask for.
            now: The current UTC time; the token expires ``expires_in`` seconds after it.

        Returns:
            The token.

        Raises:
            AuthenticationError: LWA refused the request or answered without a token.
            ThrottledError: LWA answered 429 (throttled).
            ApiError: LWA answered with a server error or 408.
            lib_amazon_api.domain.errors.RequestTimeoutError: No answer within the deadline.
            lib_amazon_api.domain.errors.NetworkError: The connection failed.
        """
        request = HttpRequest(method="POST", url=self._url, headers=_FORM_HEADERS, body=_form(grant))
        response = self._sender.send(request, operation=LWA_OPERATION)
        if response.status != HTTPStatus.OK:
            raise _refusal(response.status, response.body)
        answer = parse_or_none(LwaAnswer, response.body)
        if answer is None or not answer.access_token or answer.expires_in is None:
            raise AuthenticationError(
                "Login with Amazon answered without a usable access_token and expires_in", status=HTTPStatus.OK.value, operation=LWA_OPERATION
            )
        return AccessToken(value=answer.access_token, expires_at=now + timedelta(seconds=answer.expires_in))


def _encode(token: AccessToken) -> str:
    return CachedToken(access_token=token.value, expires_at=token.expires_at).model_dump_json()


def _decode(text: str) -> AccessToken | None:
    cached = parse_or_none(CachedToken, text)
    return AccessToken(value=cached.access_token, expires_at=cached.expires_at) if cached is not None else None


class LwaTokenProvider:
    """Hands out a valid access token for one grant.

    Thread-safe: concurrent callers share one token and at most one of them fetches a new one.
    """

    def __init__(
        self,
        *,
        grant: LwaGrant,
        client: LwaTokenClient,
        clock: Clock,
        cache: TokenCache | None = None,
        refresh_margin: float = 60.0,
    ) -> None:
        """Create the provider.

        Args:
            grant: The credentials and the grant.
            client: Performs the token request.
            clock: Supplies the current time.
            cache: Shares tokens between processes; None keeps them in this process only.
            refresh_margin: Seconds before expiry from which a token counts as expired.

        Raises:
            ValueError: ``refresh_margin`` is negative.
        """
        if refresh_margin < 0:
            raise ValueError(f"refresh_margin must be 0 or more seconds, got {refresh_margin!r}")
        self._grant = grant
        self._client = client
        self._clock = clock
        self._cache = cache
        self._margin = timedelta(seconds=refresh_margin)
        self._token: AccessToken | None = None
        self._lock = threading.Lock()

    def _usable(self, token: AccessToken | None) -> AccessToken | None:
        if token is not None and token.expires_at - self._margin > self._clock.now():
            return token
        return None

    def _from_cache(self) -> AccessToken | None:
        if self._cache is None:
            return None
        text = self._cache.get(self._grant.cache_key)
        return self._usable(_decode(text)) if text is not None else None

    def access_token(self) -> AccessToken:
        """Return a token valid for more than the refresh margin.

        Returns:
            The token.

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: Fetching a new token failed.
        """
        with self._lock:
            token = self._usable(self._token) or self._from_cache()
            if token is None:
                token = self._client.fetch(self._grant, now=self._clock.now())
                if self._cache is not None:
                    self._cache.set(self._grant.cache_key, _encode(token))
            self._token = token
            return token

    def invalidate(self) -> None:
        """Forget the token here and in the cache, so the next call fetches a new one."""
        with self._lock:
            self._token = None
            if self._cache is not None:
                self._cache.delete(self._grant.cache_key)

    def close(self) -> None:
        """Release the token client's connections; the token and the cache stay."""
        self._client.close()
