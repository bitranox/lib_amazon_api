"""Wire the transport from settings: the one place that picks concrete adapters.

Examples:
    Build a client from the layered configuration (reads ``[amazon]``)::

        from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItemsClient
        from lib_amazon_api.composition import create_transport
        from lib_amazon_api.config import load_settings

        catalog = CatalogItemsClient(create_transport(load_settings()))
        item = catalog.get_catalog_item(asin="B07N4M94X4", marketplace_ids=["ATVPDKIKX0DER"])
"""

from __future__ import annotations

import ipaddress
import random
import threading
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import __init__conf__
from .adapters.clock import SystemClock
from .adapters.http import HttpxSender
from .adapters.lwa import LWA_AUTH_URL, LwaTokenClient, LwaTokenProvider
from .adapters.rate_limiter import CallerIdentity, RateLimiter
from .adapters.sp_api_transport import RetryPolicy, SpApiTransport, TransportTarget, build_user_agent
from .adapters.token_cache import JsonFileTokenCache
from .config import AmazonSettings, ConfigurationError, default_token_cache_path
from .domain.credentials import LwaGrant

if TYPE_CHECKING:
    from collections.abc import Callable

    from .application.ports import Clock
    from .domain.credentials import GrantlessScope

__all__ = [
    "TransportOverrides",
    "create_transport",
    "shared_rate_limiter",
]

_LOOPBACK_NAMES = frozenset({"localhost"})
_limiters: dict[bool, RateLimiter] = {}
_limiters_lock = threading.Lock()


@dataclass(frozen=True, slots=True)
class TransportOverrides:
    """Replacements for the production endpoints and collaborators, for tests and tools.

    An ``http://`` URL is accepted only for a loopback host, so a token never travels in clear
    text to another machine.

    Attributes:
        endpoint: The SP-API base URL instead of the region's host.
        lwa_url: The Login with Amazon token URL instead of Amazon's.
        clock: The clock instead of the system clock.
        jitter: The backoff jitter source instead of :func:`random.random`.
        limiter: The rate limiter instead of the process-wide one.
    """

    endpoint: str | None = None
    lwa_url: str | None = None
    clock: Clock | None = None
    jitter: Callable[[], float] | None = None
    limiter: RateLimiter | None = None


def _check_url(url: str, *, name: str) -> str:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme == "https" and host:
        return url
    if parts.scheme == "http" and (host in _LOOPBACK_NAMES or _is_loopback_address(host)):
        return url
    raise ConfigurationError(f"{name} must be an https URL (http only for a loopback host)")


def _is_loopback_address(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def shared_rate_limiter(*, sandbox: bool) -> RateLimiter:
    """Return the process-wide rate limiter for production or the sandbox.

    Every transport of the process shares it, so two clients for the same seller and operation
    draw from one bucket, as Amazon counts them.
    """
    with _limiters_lock:
        limiter = _limiters.get(sandbox)
        if limiter is None:
            limiter = _limiters[sandbox] = RateLimiter(clock=SystemClock(), sandbox=sandbox)
        return limiter


def _token_provider(settings: AmazonSettings, *, scope: GrantlessScope | None, lwa_url: str, clock: Clock) -> LwaTokenProvider:
    cache_settings = settings.token_cache
    cache = None
    if cache_settings.enabled:
        cache = JsonFileTokenCache(cache_settings.path or default_token_cache_path(), lock_timeout=cache_settings.lock_timeout)
    client = LwaTokenClient(sender=HttpxSender(timeout=settings.http.lwa_timeout), url=lwa_url)
    return LwaTokenProvider(
        grant=LwaGrant(settings.credentials(), scope),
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
        ConfigurationError: Credentials or region missing, or an override URL that is not allowed.
    """
    chosen = overrides or TransportOverrides()
    region = settings.required_region()
    clock = chosen.clock or SystemClock()
    endpoint = _check_url(chosen.endpoint, name="endpoint") if chosen.endpoint else region.endpoint(sandbox=settings.sandbox)
    lwa_url = _check_url(chosen.lwa_url, name="lwa_url") if chosen.lwa_url else LWA_AUTH_URL
    http = settings.http
    if http.backoff_base > http.backoff_cap:
        raise ConfigurationError("[amazon.http] backoff_base must not exceed backoff_cap")
    retry = RetryPolicy(max_retries=http.max_retries, backoff_base=http.backoff_base, backoff_cap=http.backoff_cap, jitter=chosen.jitter or random.random)
    target = TransportTarget(
        endpoint=endpoint,
        identity=CallerIdentity(application=settings.client_id, partner=settings.partner(scope), region=region.value),
        user_agent=build_user_agent(library_version=__init__conf__.version, application=settings.application or None),
        retry=retry,
        sandbox=settings.sandbox,
    )
    return SpApiTransport(
        target=target,
        sender=HttpxSender(timeout=http.request_timeout),
        tokens=_token_provider(settings, scope=scope, lwa_url=lwa_url, clock=clock),
        limiter=chosen.limiter or shared_rate_limiter(sandbox=settings.sandbox),
        clock=clock,
    )
