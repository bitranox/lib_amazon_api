"""Domain types of the SP-API client: errors, credentials, marketplaces, rate limits.

Nothing here performs I/O or reads a clock.
"""

from __future__ import annotations

from .credentials import AccessToken, GrantlessScope, LwaCredentials, LwaGrant
from .errors import (
    AmazonApiError,
    ApiError,
    ApiErrorDetail,
    AuthenticationError,
    NetworkError,
    RequestTimeoutError,
    SandboxOnlyOperationError,
    ThrottledError,
)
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
    "LwaGrant",
    "Marketplace",
    "NetworkError",
    "RateLimitSpec",
    "RateSource",
    "Region",
    "RequestTimeoutError",
    "SandboxOnlyOperationError",
    "ThrottledError",
    "TokenBucket",
    "resolve_marketplace",
]
