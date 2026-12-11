"""Domain types of the SP-API client: errors, credentials, marketplaces, rate limits, restricted operations.

Nothing here performs I/O or reads a clock.
"""

from __future__ import annotations

from .credentials import AccessToken, GrantlessScope, LwaCredentials, LwaGrant
from .errors import (
    AmazonApiError,
    ApiError,
    ApiErrorDetail,
    AuthenticationError,
    CallTimeoutError,
    DocumentError,
    NetworkError,
    ParameterValueError,
    RequestLimitError,
    RequestTimeoutError,
    SandboxOnlyOperationError,
    ThrottledError,
)
from .marketplaces import MARKETPLACES, Marketplace, Region, resolve_marketplace
from .rate_limit import RateLimitSpec, RateSource, TokenBucket
from .restricted import RESTRICTED_OPERATIONS, DataElement, OperationKey, RestrictedOperation, RestrictedResource, restricted_operation

__all__ = [
    "MARKETPLACES",
    "RESTRICTED_OPERATIONS",
    "AccessToken",
    "AmazonApiError",
    "ApiError",
    "ApiErrorDetail",
    "AuthenticationError",
    "CallTimeoutError",
    "DataElement",
    "DocumentError",
    "GrantlessScope",
    "LwaCredentials",
    "LwaGrant",
    "Marketplace",
    "NetworkError",
    "OperationKey",
    "ParameterValueError",
    "RateLimitSpec",
    "RateSource",
    "Region",
    "RequestLimitError",
    "RequestTimeoutError",
    "RestrictedOperation",
    "RestrictedResource",
    "SandboxOnlyOperationError",
    "ThrottledError",
    "TokenBucket",
    "resolve_marketplace",
    "restricted_operation",
]
