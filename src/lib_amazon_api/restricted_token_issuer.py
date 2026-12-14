"""Restricted Data Tokens from the Tokens API, through its generated client.

Implements :class:`~lib_amazon_api.application.ports.RestrictedTokenIssuer`. It sits above the
generated clients (it sends through :class:`~lib_amazon_api.apis.tokens_2021_03_01.TokensClient`)
and below the composition root, which hands it to
:class:`~lib_amazon_api.adapters.restricted_tokens.RestrictedDataTokenProvider`.
"""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING

from .apis.tokens_2021_03_01.models import CreateRestrictedDataTokenRequest, RestrictedResource, RestrictedResourceMethod
from .domain.credentials import MAX_TOKEN_LIFETIME, AccessToken
from .domain.errors import ApiError, AuthenticationError

if TYPE_CHECKING:
    from .apis.tokens_2021_03_01 import TokensClient
    from .application.ports import Clock
    from .domain.restricted import RestrictedResource as RestrictedResourceKey

__all__ = ["TokensApiIssuer"]

#: Seconds an RDT lives when the answer leaves ``expiresIn`` out: "remains valid for one hour"
#: (sp-api-facts.md, section 3).
_RDT_DOCUMENTED_LIFETIME = 3600
_TOKENS_OPERATION = "createRestrictedDataToken"


class TokensApiIssuer:
    """Requests Restricted Data Tokens through the generated Tokens API client."""

    def __init__(self, *, client: TokensClient, clock: Clock) -> None:
        """Create the issuer.

        Args:
            client: The Tokens API client; its transport sends with the LWA access token.
            clock: Supplies the moment the token's lifetime is counted from.
        """
        self._client = client
        self._clock = clock

    def issue(self, resource: RestrictedResourceKey, *, operation: str) -> AccessToken:
        """Request an RDT for one resource.

        Args:
            resource: The method, path and personal data the token is for.
            operation: The operation the caller called, which the token is for; named in a refusal.

        Returns:
            The token; it expires ``expiresIn`` seconds after the request was sent.

        Raises:
            AuthenticationError: The Tokens API refused the request with 401 or 403 twice, the
                answer carries no token, or an ``expiresIn`` outside 1 to
                :data:`~lib_amazon_api.domain.credentials.MAX_TOKEN_LIFETIME` seconds.
            ApiError: The Tokens API answered 400 (a missing role for the data elements asked
                for, a path it issues no token for) or another error status.
            lib_amazon_api.domain.errors.AmazonApiError: The request failed otherwise.

        A 401, 403 or 400 refusal names ``operation``, what the token was asked for, the possible
        causes and the settings that send the call without a token, and ends with Amazon's answer.
        """
        # Counted from before the request, so a slow answer shortens the token's life, never extends it.
        sent_at = self._clock.now()
        wanted = RestrictedResource(
            method=RestrictedResourceMethod(resource.method),
            path=resource.path,
            data_elements=[element.value for element in resource.data_elements] or None,
        )
        try:
            answer = self._client.create_restricted_data_token(body=CreateRestrictedDataTokenRequest(restricted_resources=[wanted]))
        except AuthenticationError as exc:
            if exc.operation != _TOKENS_OPERATION:
                raise
            raise AuthenticationError.restricted_token_refused(exc, operation=operation, resource=_wanted(resource)) from None
        except ApiError as exc:
            # Only a 400, a refusal that asking again cannot change: the transport asks again after
            # a 5xx or 408 and reads the error to decide, and a 429 (ThrottledError) was retried.
            if exc.operation != _TOKENS_OPERATION or exc.status != HTTPStatus.BAD_REQUEST:
                raise
            raise ApiError.restricted_token_refused(exc, operation=operation, resource=_wanted(resource)) from None
        if not answer.restricted_data_token:
            raise AuthenticationError("createRestrictedDataToken answered without a restrictedDataToken", status=HTTPStatus.OK.value)
        lifetime = answer.expires_in if answer.expires_in is not None else _RDT_DOCUMENTED_LIFETIME
        # Zero or less would cache a token already expired (a new request per call against a
        # one-per-second limit); a huge value overflows the expiry or keeps the token forever.
        # A lifetime at or below [amazon.token_cache] refresh_margin passes this check and has
        # the same effect: the token is cached already due for renewal. Amazon documents an hour,
        # above the largest margin the setting allows (3000 seconds), so the bound stays at one second.
        if not 0 < lifetime <= MAX_TOKEN_LIFETIME:
            raise AuthenticationError(
                f"createRestrictedDataToken answered with expiresIn {lifetime}, outside 1 to {MAX_TOKEN_LIFETIME} seconds", status=HTTPStatus.OK.value
            )
        return AccessToken(value=answer.restricted_data_token, expires_at=sent_at + timedelta(seconds=lifetime))


def _wanted(resource: RestrictedResourceKey) -> str:
    elements = ", ".join(element.value for element in resource.data_elements)
    return f"{resource.method} {resource.path}" + (f" with {elements}" if elements else "")
