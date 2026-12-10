"""Domain types of the SP-API client: errors, credentials, marketplaces, rate limits.

Nothing here performs I/O or reads a clock.
"""

from __future__ import annotations

from .credentials import AccessToken, GrantlessScope, LwaCredentials
from .errors import AmazonApiError, ApiError, ApiErrorDetail, AuthenticationError, RequestTimeoutError, ThrottledError
from .marketplaces import MARKETPLACES, Marketplace, Region, resolve_marketplace
from .rate_limit import RateLimitSpec, RateSource, TokenBucket

__all__ = [
    "MARKETPLACES",
    "AccessToken",
    "AmazonApiError",
    "ApiError",
    "ApiErrorDetail",
    "AuthenticationError",
    "GrantlessScope",
    "LwaCredentials",
    "Marketplace",
    "RateLimitSpec",
    "RateSource",
    "Region",
    "RequestTimeoutError",
    "ThrottledError",
    "TokenBucket",
    "resolve_marketplace",
]
