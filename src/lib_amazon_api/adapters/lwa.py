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
from dataclasses import dataclass
from datetime import timedelta
from http import HTTPMethod, HTTPStatus
from typing import TYPE_CHECKING

from ..application.operations import HttpRequest
from ..domain.credentials import AccessToken
from ..domain.errors import ApiError, AuthenticationError, ThrottledError, shown_text
from .freshness import is_fresh, refresh_margin_from
from .statuses import is_transient_refusal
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
    if is_transient_refusal(status):
        return ApiError(status=status, operation=LWA_OPERATION)
    answer = parse_or_none(LwaAnswer, body=body)
    parts = (answer.error, answer.error_description) if answer is not None else ()
    reason = shown_text(": ".join(part for part in parts if part)) or "no error details"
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
            lib_amazon_api.domain.errors.NetworkError: The connection failed, or the answer's
                content-encoding did not decode.
        """
        request = HttpRequest(method=HTTPMethod.POST, url=self._url, headers=_FORM_HEADERS, body=_form(grant))
        response = self._sender.send(request, operation=LWA_OPERATION)
        if response.status != HTTPStatus.OK:
            raise _refusal(response.status, response.body)
        answer = parse_or_none(LwaAnswer, body=response.body)
        if answer is None or not answer.access_token or answer.expires_in is None:
            raise AuthenticationError(
                "Login with Amazon answered without a usable access_token and expires_in", status=HTTPStatus.OK.value, operation=LWA_OPERATION
            )
        return AccessToken(value=answer.access_token, expires_at=now + timedelta(seconds=answer.expires_in))


@dataclass(frozen=True, slots=True)
class _HeldToken:
    """An access token and whether it was fetched because the token before it was refused."""

    token: AccessToken
    renewed: bool


def _encode(held: _HeldToken) -> str:
    return CachedToken(access_token=held.token.value, expires_at=held.token.expires_at, renewed=held.renewed).model_dump_json()


def _decode(text: str) -> _HeldToken | None:
    """Return the cached token with its renewed mark, or None for a damaged entry."""
    cached = parse_or_none(CachedToken, body=text)
    if cached is None:
        return None
    return _HeldToken(token=AccessToken(value=cached.access_token, expires_at=cached.expires_at), renewed=cached.renewed)


def _stale(text: str, *, now: datetime) -> bool:
    """Tell whether a cached entry can no longer be used: damaged, or its token expired."""
    decoded = _decode(text)
    return decoded is None or decoded.token.expires_at <= now


def _holds(text: str, token: AccessToken) -> bool:
    decoded = _decode(text)
    return decoded is not None and decoded.token.value == token.value


class LwaTokenProvider:
    """Hands out a valid access token for one grant.

    Thread-safe: concurrent callers share one token and at most one of them fetches a new one.

    A refused token is renewed at most once: :meth:`invalidate` drops a token that was fetched the
    usual way (an expired token is refused too), and the token fetched in its place is marked
    ``renewed``, also in the shared cache. A refusal of a renewed token is not renewed again: a
    newer token would be refused alike (the application lacks a role, say), and renewing on every
    call would cost one Login with Amazon request per call for every process sharing the cache.
    The cache entry is removed only while it still holds the refused token, so a newer token
    another process stored in the meantime stays. Until a new token is in hand, a cache entry
    holding the refused token is passed over, so a delete that failed cannot hand it out again.
    """

    def __init__(
        self,
        *,
        grant: LwaGrant,
        client: LwaTokenClient,
        clock: Clock,
        cache: TokenCache | None = None,
        refresh_margin: float,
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
        self._margin = refresh_margin_from(refresh_margin)
        self._grant = grant
        self._client = client
        self._clock = clock
        self._cache = cache
        self._held: _HeldToken | None = None
        # Set by invalidate() to the refused token's value: the next token handed out replaces it.
        # Kept until a new token is in hand, because the cache may still hold the refused one (its
        # delete can fail: an unwritable folder, a full disk, a lock timeout).
        self._refused: str | None = None
        self._lock = threading.Lock()

    def _usable(self, token: AccessToken | None) -> AccessToken | None:
        if token is not None and is_fresh(token, now=self._clock.now(), margin=self._margin):
            return token
        return None

    def _from_cache(self) -> _HeldToken | None:
        """Return the cached token with its renewed mark, unless it is expired or the one being replaced."""
        if self._cache is None:
            return None
        text = self._cache.get(self._grant.cache_key)
        decoded = _decode(text) if text is not None else None
        if decoded is None or self._usable(decoded.token) is None or decoded.token.value == self._refused:
            return None
        return decoded

    def access_token(self) -> AccessToken:
        """Return a token valid for more than the refresh margin.

        Returns:
            The token.

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: Fetching a new token failed.
        """
        with self._lock:
            usable = self._usable(self._held.token if self._held is not None else None)
            if usable is not None:
                return usable
            held = self._from_cache()
            if held is None:
                held = _HeldToken(token=self._client.fetch(self._grant, now=self._clock.now()), renewed=self._refused is not None)
                if self._cache is not None:
                    now = self._clock.now()
                    self._cache.set(self._grant.cache_key, value=_encode(held), stale=lambda text: _stale(text, now=now))
            self._held = held
            self._refused = None
            return held.token

    def can_renew(self, refused: AccessToken) -> bool:
        """Tell whether a refusal of ``refused`` is worth renewing the token for.

        Args:
            refused: The token the SP-API refused.

        Returns:
            False when ``refused`` is the token held and was itself fetched after a refusal;
            True otherwise: after :meth:`invalidate`, the next :meth:`access_token` hands out
            another token (a new one, or one already in its place).
        """
        with self._lock:
            held = self._held
            return not (held is not None and held.renewed and held.token.value == refused.value)

    def invalidate(self, refused: AccessToken) -> None:
        """Drop ``refused`` here and in the cache, unless :meth:`can_renew` answers False for it.

        Args:
            refused: The token the SP-API refused.
        """
        with self._lock:
            held = self._held
            if held is None or held.token.value != refused.value or held.renewed:
                return
            self._held = None
            self._refused = refused.value
            if self._cache is not None:
                self._cache.delete(self._grant.cache_key, holding=lambda text: _holds(text, refused))

    def close(self) -> None:
        """Release the token client's connections; the token and the cache stay."""
        self._client.close()
