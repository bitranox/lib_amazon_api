"""Domain types of the SP-API client: errors, credentials, document limits, marketplaces, rate limits, restricted operations.

Nothing here performs I/O or reads a clock.
"""

from __future__ import annotations

from .credentials import AccessToken, GrantlessScope, LwaCredentials, LwaGrant
from .documents import DEFAULT_MAX_DOCUMENT_BYTES, DEFAULT_MAX_ROW_BYTES, DocumentLimits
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
    UnexpectedResponseError,
)
from .marketplaces import MARKETPLACES, Marketplace, Region, resolve_marketplace
from .rate_limit import OverrideKey, RateLimitSpec, RateOverride, RatePolicy, RateSource, TokenBucket, parse_override_key
from .restricted import RESTRICTED_OPERATIONS, DataElement, OperationKey, RestrictedOperation, RestrictedResource, restricted_operation

__all__ = [
    "DEFAULT_MAX_DOCUMENT_BYTES",
    "DEFAULT_MAX_ROW_BYTES",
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
    "DocumentLimits",
    "GrantlessScope",
    "LwaCredentials",
    "LwaGrant",
    "Marketplace",
    "NetworkError",
    "OperationKey",
    "OverrideKey",
    "ParameterValueError",
    "RateLimitSpec",
    "RateOverride",
    "RatePolicy",
    "RateSource",
    "Region",
    "RequestLimitError",
    "RequestTimeoutError",
    "RestrictedOperation",
    "RestrictedResource",
    "SandboxOnlyOperationError",
    "ThrottledError",
    "TokenBucket",
    "UnexpectedResponseError",
    "parse_override_key",
    "resolve_marketplace",
    "restricted_operation",
]
