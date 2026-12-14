"""Domain types of the SP-API client: errors, credentials, document limits, marketplaces, rate limits, restricted operations.

Nothing here performs I/O or reads a clock.
"""

from __future__ import annotations

from .credentials import AccessToken, GrantlessScope, LwaCredentials, LwaGrant
from .documents import DEFAULT_MAX_DOCUMENT_BYTES, DEFAULT_MAX_ROW_BYTES, DocumentLimits
from .errors import (
    SHOWN_PROBLEMS,
    TOKENS_OPERATION,
    AmazonApiError,
    ApiError,
    ApiErrorDetail,
    AuthenticationError,
    CallTimeoutError,
    DocumentError,
    LimitKeyword,
    NetworkError,
    ParameterValueError,
    RequestLimitError,
    RequestTimeoutError,
    SandboxOnlyOperationError,
    ThrottledError,
    UnexpectedResponseError,
    problem_line,
    shown_text,
)
from .marketplaces import MARKETPLACES, Marketplace, Region, resolve_marketplace
from .operation_key import OVERRIDE_METHODS, OperationKey, parse_operation_key
from .rate_limit import RateLimitSpec, RateOverride, RatePolicy, RateSource, TokenBucket
from .restricted import RESTRICTED_OPERATIONS, DataElement, RestrictedOperation, RestrictedResource, restricted_operation

__all__ = [
    "DEFAULT_MAX_DOCUMENT_BYTES",
    "DEFAULT_MAX_ROW_BYTES",
    "MARKETPLACES",
    "OVERRIDE_METHODS",
    "RESTRICTED_OPERATIONS",
    "SHOWN_PROBLEMS",
    "TOKENS_OPERATION",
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
    "LimitKeyword",
    "LwaCredentials",
    "LwaGrant",
    "Marketplace",
    "NetworkError",
    "OperationKey",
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
    "parse_operation_key",
    "problem_line",
    "resolve_marketplace",
    "restricted_operation",
    "shown_text",
]
