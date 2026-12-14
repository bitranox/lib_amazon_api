"""Wire the transport from settings: the one place that picks concrete adapters.

Examples:
    Build a client from the layered configuration (reads ``[amazon]``)::

        from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
        from lib_amazon_api.composition import create_transport
        from lib_amazon_api.config import load_settings

        with create_transport(load_settings()) as transport:
            catalog = CatalogItems20220401Client(transport)
            item = catalog.get_catalog_item(asin="B07N4M94X4", marketplace_ids=["ATVPDKIKX0DER"])
"""

from __future__ import annotations

import importlib
import pkgutil
import random
import threading
from dataclasses import dataclass, replace
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING

from . import __init__conf__, apis
from .adapters.clock import SystemClock
from .adapters.documents_http import HttpxDocumentTransfer
from .adapters.http import HttpxSender
from .adapters.lwa import LWA_AUTH_URL, LwaTokenClient, LwaTokenProvider
from .adapters.rate_limiter import CallerIdentity, RateLimiter
from .adapters.restricted_tokens import RestrictedDataTokenProvider
from .adapters.sp_api_transport import RetryPolicy, SpApiTransport, TokenSources, TransportTarget, build_user_agent
from .adapters.token_cache import JsonFileTokenCache
from .adapters.urls import HTTPS_OR_LOOPBACK_RULE, is_http_loopback, is_https_or_loopback
from .apis.tokens_2021_03_01 import TokensClient
from .apis.tokens_2021_03_01.models import CreateRestrictedDataTokenRequest, RestrictedResource, RestrictedResourceMethod
from .application.operations import OperationSpec
from .config import AmazonSettings, ConfigurationError, DocumentSettings, HttpSettings, default_token_cache_path
from .documents import DocumentPolicy
from .domain.credentials import MAX_TOKEN_LIFETIME, AccessToken, LwaGrant
from .domain.errors import ApiError, AuthenticationError
from .domain.rate_limit import OverrideKey

if TYPE_CHECKING:
    from collections.abc import Callable

    from .application.ports import Clock
    from .domain.credentials import GrantlessScope
    from .domain.rate_limit import RatePolicy
    from .domain.restricted import RestrictedResource as RestrictedResourceKey

__all__ = [
    "TokensApiIssuer",
    "TransportOverrides",
    "create_document_policy",
    "create_document_transfer",
    "create_transport",
    "shared_rate_limiter",
]

#: Seconds an RDT lives when the answer leaves ``expiresIn`` out: "remains valid for one hour"
#: (sp-api-facts.md, section 3).
_RDT_DOCUMENTED_LIFETIME = 3600
_TOKENS_OPERATION = "createRestrictedDataToken"
_limiters: dict[tuple[bool, RatePolicy | None], RateLimiter] = {}
_limiters_lock = threading.Lock()


@dataclass(frozen=True, slots=True)
class TransportOverrides:
    """Replacements for the production endpoints and collaborators, for tests and tools.

    An ``http://`` URL is accepted only for a loopback host, so a token never travels in clear
    text to another machine.

    Attributes:
        endpoint: The SP-API base URL instead of the region's host.
        production_endpoint: The production SP-API base URL instead of the region's production
            host; used only with ``sandbox = true``, where Restricted Data Tokens are requested
            from production.
        lwa_url: The Login with Amazon token URL instead of Amazon's.
        clock: The clock instead of the system clock.
        jitter: The backoff jitter source instead of :func:`random.random`.
        limiter: The rate limiter instead of the process-wide one; it keeps its own policy, so
            ``[amazon.rate_limit]`` does not apply to it.
    """

    endpoint: str | None = None
    production_endpoint: str | None = None
    lwa_url: str | None = None
    clock: Clock | None = None
    jitter: Callable[[], float] | None = None
    limiter: RateLimiter | None = None


def _check_url(url: str, *, name: str) -> str:
    if is_https_or_loopback(url):
        return url
    raise ConfigurationError(f"{name} {HTTPS_OR_LOOPBACK_RULE}")


def shared_rate_limiter(*, sandbox: bool, policy: RatePolicy | None = None) -> RateLimiter:
    """Return the process-wide rate limiter for production or the sandbox, under ``policy``.

    Every transport of the process with the same ``[amazon.rate_limit]`` shares it, so two clients
    for the same seller and operation draw from one bucket, as Amazon counts them.

    Args:
        sandbox: The limiter of the sandbox hosts.
        policy: How the process adjusts Amazon's numbers; None takes them as they are.

    Returns:
        The limiter.
    """
    with _limiters_lock:
        limiter = _limiters.get((sandbox, policy))
        if limiter is None:
            limiter = _limiters[sandbox, policy] = RateLimiter(clock=SystemClock(), sandbox=sandbox, policy=policy)
        return limiter


def _operation_keys(api: str) -> frozenset[OverrideKey]:
    """Return every key that names an operation of a generated package: with and without its method; none for an unknown package."""
    if api not in {module.name for module in pkgutil.iter_modules(apis.__path__) if not module.name.startswith("_")}:
        return frozenset()
    client = importlib.import_module(f"{apis.__name__}.{api}.client")
    specs = [value for value in vars(client).values() if isinstance(value, OperationSpec)]
    return frozenset(OverrideKey(api=api, operation_id=spec.operation_id, method=method) for spec in specs for method in (None, spec.method))


def _rate_policy(settings: AmazonSettings) -> RatePolicy:
    """Return ``[amazon.rate_limit]`` as the limiter takes it, refusing an override that names no operation."""
    policy = settings.rate_limit.policy
    for key, _ in policy.overrides:
        if key not in _operation_keys(key.api):
            raise ConfigurationError(
                f"[amazon.rate_limit] overrides: '{key}' names no operation of a generated client "
                "(write <api>.<operationId> or <api>.<operationId>.<METHOD>, for example orders_v0.getOrder or shipping_v2.linkCarrierAccount.POST)"
            )
    return policy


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


def _token_provider(settings: AmazonSettings, *, scope: GrantlessScope | None, lwa_url: str, clock: Clock) -> LwaTokenProvider:
    cache_settings = settings.token_cache
    cache = None
    if cache_settings.enabled:
        cache = JsonFileTokenCache(cache_settings.path or default_token_cache_path(), lock_timeout=cache_settings.lock_timeout)
    credentials = settings.credentials()
    # Checked here, not by LwaGrant's ValueError: a configuration that lacks it is the caller's to
    # fix, and create_transport promises ConfigurationError for that (the CLI turns it into exit 2).
    if scope is None and credentials.refresh_token is None:
        raise ConfigurationError("[amazon] refresh_token must be set for calls on behalf of a selling partner (or pass a grantless scope)")
    client = LwaTokenClient(sender=HttpxSender(timeout=settings.http.lwa_timeout), url=lwa_url)
    return LwaTokenProvider(
        grant=LwaGrant(credentials, scope),
        client=client,
        clock=clock,
        cache=cache,
        refresh_margin=cache_settings.refresh_margin,
    )


def create_transport(
    settings: AmazonSettings,
    *,
    scope: GrantlessScope | None = None,
    overrides: TransportOverrides | None = None,
) -> SpApiTransport:
    """Build the transport the generated clients send through.

    Args:
        settings: The ``[amazon]`` settings.
        scope: A grantless scope for operations that take no selling partner authorization;
            None uses the refresh token.
        overrides: Replacement endpoints and collaborators; None for production.

    Returns:
        The transport.

    Raises:
        ConfigurationError: Credentials or region missing (the refresh token too, unless ``scope``
            is given), an override URL that is not allowed, or an ``[amazon.rate_limit]``
            override that names no operation.
    """
    chosen = overrides or TransportOverrides()
    clock = chosen.clock or SystemClock()
    lwa_url = _check_url(chosen.lwa_url, name="lwa_url") if chosen.lwa_url else LWA_AUTH_URL
    production = _check_url(chosen.production_endpoint, name="production_endpoint") if chosen.production_endpoint else None
    target = _target(settings, scope=scope, chosen=chosen)
    sender = HttpxSender(timeout=settings.http.request_timeout)
    tokens = _token_provider(settings, scope=scope, lwa_url=lwa_url, clock=clock)
    policy = _rate_policy(settings)
    limiter = chosen.limiter or shared_rate_limiter(sandbox=settings.sandbox, policy=policy)

    def transport(on: TransportTarget, *, sources: TokenSources, through: RateLimiter) -> SpApiTransport:
        return SpApiTransport(target=on, sender=sender, tokens=sources, limiter=through, clock=clock)

    plain = transport(target, sources=TokenSources(access=tokens), through=limiter)
    # A grantless scope has no selling partner whose personal data an RDT could unlock.
    if scope is not None or not settings.restricted_data.enabled:
        return plain
    # A sandbox call to a restricted operation needs an RDT from production (sp-api-facts.md,
    # section 3): the sandbox Tokens API answers only its static examples. Same LWA token.
    issuing = plain
    if settings.sandbox:
        production_target = replace(target, endpoint=production or settings.required_region().endpoint(sandbox=False), sandbox=False)
        production_limiter = chosen.limiter or shared_rate_limiter(sandbox=False, policy=policy)
        issuing = transport(production_target, sources=TokenSources(access=tokens), through=production_limiter)
    restricted = _restricted_source(settings, issuing=issuing, clock=clock)
    return transport(target, sources=TokenSources(access=tokens, restricted=restricted), through=limiter)


def _target(settings: AmazonSettings, *, scope: GrantlessScope | None, chosen: TransportOverrides) -> TransportTarget:
    """Return where calls go, who sends them and how they are retried."""
    region = settings.required_region()
    endpoint = _check_url(chosen.endpoint, name="endpoint") if chosen.endpoint else region.endpoint(sandbox=settings.sandbox)
    return TransportTarget(
        endpoint=endpoint,
        identity=CallerIdentity(application=settings.credentials().client_id, partner=settings.partner(scope), region=region.value),
        user_agent=build_user_agent(library_version=__init__conf__.version, application=settings.application),
        retry=_retry_policy(settings.http, jitter=chosen.jitter),
        sandbox=settings.sandbox,
        call_timeout=settings.http.call_timeout,
    )


def _retry_policy(section: HttpSettings | DocumentSettings, *, jitter: Callable[[], float] | None) -> RetryPolicy:
    """Return the retry policy of ``section``; its settings model already holds backoff_base within backoff_cap."""
    return RetryPolicy(max_retries=section.max_retries, backoff_base=section.backoff_base, backoff_cap=section.backoff_cap, jitter=jitter or random.random)


def _restricted_source(settings: AmazonSettings, *, issuing: SpApiTransport, clock: Clock) -> RestrictedDataTokenProvider:
    """Return the Restricted Data Token source whose tokens the Tokens API issues through ``issuing``."""
    return RestrictedDataTokenProvider(
        issuer=TokensApiIssuer(client=TokensClient(issuing), clock=clock),
        clock=clock,
        data_elements=settings.restricted_data.data_elements,
        refresh_margin=settings.token_cache.refresh_margin,
        report_documents=settings.restricted_data.report_documents,
    )


def create_document_transfer(settings: AmazonSettings, *, overrides: TransportOverrides | None = None) -> HttpxDocumentTransfer:
    """Build what moves feed and report document content to and from its presigned URLs.

    Pass it to :class:`lib_amazon_api.documents.FeedDocuments` and
    :class:`lib_amazon_api.documents.ReportDocuments` together with
    :func:`create_document_policy`'s policy, which says how they retry a failed transfer.
    A presigned URL must be https; plain http to a loopback host is allowed only when the
    overridden SP-API ``endpoint`` is itself an http loopback URL (a local test server),
    since the URL comes from that endpoint's answer.

    Args:
        settings: The ``[amazon]`` settings; ``[amazon.documents] socket_timeout`` bounds each
            socket operation of a transfer.
        overrides: Only its ``endpoint`` is read; pass the overrides given to
            :func:`create_transport`.

    Returns:
        The transfer.
    """
    endpoint = (overrides or TransportOverrides()).endpoint
    return HttpxDocumentTransfer(timeout=settings.documents.socket_timeout, loopback=endpoint is not None and is_http_loopback(endpoint))


def create_document_policy(settings: AmazonSettings, *, overrides: TransportOverrides | None = None) -> DocumentPolicy:
    """Build how the document helpers retry a transfer and bound a typed parse, from ``[amazon.documents]``.

    Args:
        settings: The ``[amazon]`` settings; ``[amazon.documents]`` sets the retries and the
            byte limits of a typed parse (``max_document_bytes``, ``max_row_bytes``).
        overrides: Only its ``clock`` (URL ages and backoff sleeps) and ``jitter`` are read.

    Returns:
        The policy to pass to :class:`lib_amazon_api.documents.FeedDocuments` and
        :class:`lib_amazon_api.documents.ReportDocuments`.
    """
    chosen = overrides or TransportOverrides()
    documents = settings.documents
    return DocumentPolicy(retry=_retry_policy(documents, jitter=chosen.jitter), limits=documents.limits, clock=chosen.clock or SystemClock())
