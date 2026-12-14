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
from .application.operations import OperationSpec
from .config import AmazonSettings, ConfigurationError, DocumentSettings, HttpSettings, default_token_cache_path
from .documents import DocumentPolicy
from .domain.credentials import LwaGrant
from .domain.rate_limit import OverrideKey
from .restricted_token_issuer import TokensApiIssuer

if TYPE_CHECKING:
    from collections.abc import Callable

    from .application.ports import Clock
    from .domain.credentials import GrantlessScope
    from .domain.rate_limit import RatePolicy

__all__ = [
    "TransportOverrides",
    "create_document_policy",
    "create_document_transfer",
    "create_transport",
    "shared_rate_limiter",
]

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
