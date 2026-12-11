"""Login with Amazon (LWA) credentials and access tokens, with redacted representations.

A secret never reaches ``repr()``, ``str()``, a log line or a pytest assertion diff: the
classes here write their own ``__repr__`` and ``__eq__`` instead of the dataclass-generated
ones, which would print every field.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

__all__ = [
    "MAX_TOKEN_LIFETIME",
    "AccessToken",
    "GrantlessScope",
    "LwaCredentials",
    "LwaGrant",
]

_REDACTED = "'***'"

#: The longest lifetime in seconds an access token or a Restricted Data Token answer may claim.
#: Amazon documents one hour for both; a day leaves room and keeps the expiry inside what a
#: ``timedelta`` can hold, so an absurd answer is refused instead of crashing or caching forever.
MAX_TOKEN_LIFETIME = 86400


class GrantlessScope(StrEnum):
    """The scopes of the ``client_credentials`` grant (grantless operations).

    Source: the "Step 1" section of the SP-API "Connecting to the Selling Partner API" page
    (docs/systemdesign/sp-api-facts.md, section 1).
    """

    NOTIFICATIONS = "sellingpartnerapi::notifications"
    CLIENT_CREDENTIAL_ROTATION = "sellingpartnerapi::client_credential:rotation"
    SHIPMENTS_TRACK = "sellingpartnerapi::shipments:track"


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class LwaCredentials:
    """The LWA application credentials and, for seller calls, a refresh token.

    Attributes:
        client_id: The LWA client identifier of the application.
        client_secret: The LWA client secret.
        refresh_token: The selling partner's refresh token; None for an application that only
            makes grantless calls.

    Examples:
        >>> creds = LwaCredentials(client_id="amzn1.application-oa2-client.x", client_secret="s3cret", refresh_token="Atzr|r")
        >>> creds
        LwaCredentials(client_id='amzn1.application-oa2-client.x', client_secret='***', refresh_token='***')
        >>> "s3cret" in repr(creds) or "Atzr" in str(creds)
        False
    """

    client_id: str
    client_secret: str
    refresh_token: str | None = None

    def __post_init__(self) -> None:
        if not self.client_id or not self.client_secret:
            raise ValueError("LWA credentials need a client_id and a client_secret")
        if self.refresh_token is not None and not self.refresh_token:
            raise ValueError("refresh_token must be None or a non-empty string")

    def __repr__(self) -> str:
        refresh = "None" if self.refresh_token is None else _REDACTED
        return f"LwaCredentials(client_id={self.client_id!r}, client_secret={_REDACTED}, refresh_token={refresh})"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, LwaCredentials):
            return NotImplemented
        return (self.client_id, self.client_secret, self.refresh_token) == (other.client_id, other.client_secret, other.refresh_token)

    def __hash__(self) -> int:
        return hash((self.client_id, self.client_secret, self.refresh_token))

    def cache_identity(self, scope: GrantlessScope | None) -> str:
        """Return a key naming these credentials and grant without revealing any secret.

        The refresh token stands for the selling partner's authorization, so it is part of the
        identity, but only as a truncated SHA-256 digest.

        Args:
            scope: The grantless scope, or None for the refresh-token grant.

        Returns:
            A string safe to use as a cache key or in a log line.

        Examples:
            >>> creds = LwaCredentials(client_id="cid", client_secret="sec", refresh_token="tok")
            >>> creds.cache_identity(None).startswith("cid:refresh:")
            True
            >>> creds.cache_identity(GrantlessScope.NOTIFICATIONS)
            'cid:scope:sellingpartnerapi::notifications'
        """
        if scope is not None:
            return f"{self.client_id}:scope:{scope.value}"
        digest = hashlib.sha256((self.refresh_token or "").encode("utf-8")).hexdigest()[:16]
        return f"{self.client_id}:refresh:{digest}"


@dataclass(frozen=True, slots=True)
class LwaGrant:
    """What a token request asks for: the credentials and the grant.

    Its repr is safe: :class:`LwaCredentials` redacts its own secrets.

    Attributes:
        credentials: The application's credentials.
        scope: The grantless scope (``client_credentials`` grant), or None for the
            ``refresh_token`` grant, which then needs ``credentials.refresh_token``.

    Examples:
        >>> grant = LwaGrant(LwaCredentials(client_id="cid", client_secret="sec", refresh_token="tok"))
        >>> grant.cache_key.startswith("lwa:cid:refresh:")
        True
        >>> LwaGrant(LwaCredentials(client_id="cid", client_secret="sec"))
        Traceback (most recent call last):
        ...
        ValueError: the refresh_token grant needs a refresh_token; give one or choose a grantless scope
    """

    credentials: LwaCredentials
    scope: GrantlessScope | None = None

    def __post_init__(self) -> None:
        if self.scope is None and self.credentials.refresh_token is None:
            raise ValueError("the refresh_token grant needs a refresh_token; give one or choose a grantless scope")

    @property
    def cache_key(self) -> str:
        """A key naming this grant without any secret, for the token cache."""
        return "lwa:" + self.credentials.cache_identity(self.scope)


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class AccessToken:
    """An LWA access token and the moment it expires.

    Attributes:
        value: The token sent in ``x-amz-access-token``.
        expires_at: Timezone-aware expiry time.

    Examples:
        >>> from datetime import datetime, timezone
        >>> AccessToken(value="Atza|secret", expires_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
        AccessToken(value='***', expires_at='2026-01-01T00:00:00+00:00')
    """

    value: str
    expires_at: datetime

    def __repr__(self) -> str:
        return f"AccessToken(value={_REDACTED}, expires_at={self.expires_at.isoformat()!r})"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, AccessToken):
            return NotImplemented
        return (self.value, self.expires_at) == (other.value, other.expires_at)

    def __hash__(self) -> int:
        return hash((self.value, self.expires_at))
