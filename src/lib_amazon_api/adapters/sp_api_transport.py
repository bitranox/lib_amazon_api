"""The SP-API transport: rate limit, access token, headers, retries and typed errors.

Implements :class:`~lib_amazon_api.application.ports.OperationTransport`, the only thing the
generated clients call. One call goes:

1. wait for the rate limiter;
2. take the access token (the provider refreshes it when needed); for a restricted operation
   the Restricted Data Token from the restricted-token source instead, when it holds one;
3. send with ``x-amz-access-token``, ``x-amz-date`` and the required ``user-agent``, under the
   sender's hard deadline (a timeout is never retried: the deadline is the caller's budget);
4. a 2xx answer is returned; a ``x-amzn-RateLimit-Limit`` header on it adjusts the bucket;
5. a 401 or 403 drops the token it was sent with and is tried once more with a new one; a second
   refusal keeps that fresh token and raises :class:`~lib_amazon_api.domain.errors.AuthenticationError`,
   and so does a later refusal of it: a token fetched after a refusal is not renewed again;
6. a 429 empties the bucket and is retried with backoff; a 5xx, a connection that failed
   before an answer arrived and an answer whose content-encoding did not decode (both
   :class:`~lib_amazon_api.domain.errors.NetworkError`) are retried
   the same way, but only for an idempotent method (Amazon sends neither ``Retry-After`` nor a
   rate header with a 429, sp-api-facts.md section 4);
7. anything else raises :class:`~lib_amazon_api.domain.errors.ApiError` with Amazon's errors.

A token request that fails in step 2 before anything was sent to the SP-API host - a failed
connection, a 5xx or 408, or a Login with Amazon 429 - is retried with the same backoff and
budget for every method, since the call itself has not been sent yet; the rate limiter gets
back the token step 1 took, because Amazon counted nothing. The Tokens API request
for a Restricted Data Token goes through a transport of its own, which retries its access-token
request already; only the Tokens API's own failure is retried here.

The backoff before retry ``n`` (1-based) is "equal jitter": half of
``min(cap, base * 2**(n-1))`` plus a random share of the other half.

The whole call, every step above included, runs under one
:class:`~lib_amazon_api.adapters.call_budget.CallBudget` of :attr:`TransportTarget.call_timeout`
seconds: a rate-limiter wait or a backoff that would reach its end raises
:class:`~lib_amazon_api.domain.errors.CallTimeoutError` before sleeping, and each exchange (token
requests included) gets at most what is left.
"""

from __future__ import annotations

import platform
import random
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING

from ..application.operations import HttpRequest
from ..domain.errors import ApiError, ApiErrorDetail, AuthenticationError, CallTimeoutError, NetworkError, SandboxOnlyOperationError, ThrottledError
from .call_budget import call_budget
from .deadline import validate_timeout
from .lwa import LWA_OPERATION
from .statuses import is_server_error, is_success, is_transient_refusal
from .wire import SpApiErrorBody, parse_or_none

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Self

    from ..application.operations import OperationRequest, OperationSpec, RawResponse
    from ..application.ports import AccessTokenSource, Clock, HttpSender, RestrictedTokenSource
    from ..domain.credentials import AccessToken
    from .call_budget import CallBudget
    from .rate_limiter import CallerIdentity, RateLimiter

__all__ = [
    "RetryPolicy",
    "SpApiTransport",
    "TokenSources",
    "TransportTarget",
    "build_user_agent",
]

_DATE_FORMAT = "%Y%m%dT%H%M%SZ"
_USER_AGENT_LIMIT = 500
_AUTH_STATUSES = frozenset({401, 403})


def build_user_agent(*, library_version: str, application: str | None = None) -> str:
    """Return the ``user-agent`` the SP-API requires, at most 500 characters.

    Amazon asks for ``AppName/AppVersion (Language=LanguageName/LanguageVersion; Platform=...)``
    (sp-api-facts.md section 2). The library names itself; an application name, when given,
    goes in front.

    Args:
        library_version: This library's version.
        application: ``Name/Version`` of the application using the library, or None.

    Returns:
        The header value.

    Examples:
        >>> build_user_agent(library_version="1.0", application="MyTool/2.1").startswith("MyTool/2.1 lib_amazon_api/1.0 (Language=Python/")
        True
    """
    own = f"lib_amazon_api/{library_version} (Language=Python/{platform.python_version()}; Platform={platform.system()}/{platform.release()})"
    text = f"{application.strip()} {own}" if application and application.strip() else own
    # Control characters would break the header line; the limit is Amazon's.
    cleaned = "".join(char if char.isprintable() and char.isascii() else " " for char in text)
    return cleaned[:_USER_AGENT_LIMIT]


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How often and how patiently throttled and failed calls are retried.

    Attributes:
        max_retries: Retries after the first attempt (0 sends once).
        backoff_base: Seconds of the first backoff step.
        backoff_cap: Longest backoff step, in seconds.
        jitter: Returns a number in [0, 1) that spreads each wait; tests pass a fixed one.

    Examples:
        >>> RetryPolicy(max_retries=3, backoff_base=1.0, backoff_cap=4.0).step(3)
        4.0
        >>> RetryPolicy(max_retries=3, backoff_base=1.0, backoff_cap=4.0, jitter=lambda: 0.5).wait(2)
        1.5
    """

    max_retries: int
    backoff_base: float
    backoff_cap: float
    jitter: Callable[[], float] = field(default=random.random, compare=False)

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError(f"max_retries must be 0 or more, got {self.max_retries}")
        if not 0 < self.backoff_base <= self.backoff_cap:
            raise ValueError("backoff_base must be above 0 and at most backoff_cap")

    def step(self, retry: int) -> float:
        """Return the full backoff step before retry ``retry`` (1-based), before jitter."""
        return min(self.backoff_cap, self.backoff_base * 2 ** (retry - 1))

    def wait(self, retry: int) -> float:
        """Return the wait before retry ``retry`` (1-based): half the step plus a random share of the other half."""
        step = self.step(retry)
        return step / 2 + self.jitter() * step / 2


def _errors(body: bytes) -> tuple[ApiErrorDetail, ...]:
    parsed = parse_or_none(SpApiErrorBody, body)
    if parsed is None:
        return ()
    return tuple(ApiErrorDetail(code=entry.code, message=entry.message, details=entry.details) for entry in parsed.errors)


@dataclass(frozen=True, slots=True, kw_only=True)
class TransportTarget:
    """Where and as whom the transport sends.

    Attributes:
        endpoint: Base URL, for example ``https://sellingpartnerapi-eu.amazon.com``.
        identity: Who calls (for the rate limiter).
        user_agent: The ``user-agent`` header value.
        retry: The retry policy.
        sandbox: The endpoint is a sandbox; only then are sandbox-only operations sent.
        call_timeout: Seconds one call may take in all: limiter waits, token requests, every
            exchange, every retry and backoff.

    Raises:
        TypeError: ``call_timeout`` is not a number.
        ValueError: ``call_timeout`` is not a finite number above 0 and at most 2147483.
    """

    endpoint: str
    identity: CallerIdentity
    user_agent: str
    retry: RetryPolicy
    sandbox: bool = False
    call_timeout: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "call_timeout", validate_timeout(self.call_timeout))


@dataclass(frozen=True, slots=True)
class TokenSources:
    """The tokens calls are sent with.

    Attributes:
        access: Hands out the LWA access token.
        restricted: Hands out Restricted Data Tokens for restricted operations; None sends
            every call with the access token.
    """

    access: AccessTokenSource
    restricted: RestrictedTokenSource | None = None


def _sent_again(error: NetworkError | ApiError) -> bool:
    """Whether a failed token request may be sent again: a failed connection, a 5xx or 408, an LWA 429."""
    if isinstance(error, NetworkError):
        return True
    if isinstance(error, ThrottledError):
        # The Tokens API's own 429 was already retried by the transport it went through.
        return error.operation == LWA_OPERATION
    return is_transient_refusal(error.status)


class _TokenUnavailableError(Exception):
    """A token request failed in a way worth asking again; nothing was sent to the SP-API host."""

    def __init__(self, error: NetworkError | ApiError) -> None:
        super().__init__(str(error))
        self.error = error


@dataclass(frozen=True, slots=True)
class _SentToken:
    """The token one attempt goes with, and whether it is the operation's Restricted Data Token."""

    token: AccessToken
    restricted: bool


@dataclass(slots=True)
class _Attempts:
    sent: int = 0
    retries: int = 0
    auth_retried: bool = False
    # The token the last attempt was sent with.
    token: _SentToken | None = None


class SpApiTransport:
    """Sends generated operation calls to one SP-API endpoint for one caller."""

    def __init__(
        self,
        *,
        target: TransportTarget,
        sender: HttpSender,
        tokens: TokenSources,
        limiter: RateLimiter,
        clock: Clock,
    ) -> None:
        """Create the transport.

        Args:
            target: Endpoint, caller identity, user agent and retry policy.
            sender: Performs one HTTP exchange under the deadline.
            tokens: Hand out the access token and the Restricted Data Tokens.
            limiter: The process's rate limiter.
            clock: Supplies the date header and sleeps between retries.
        """
        self._endpoint = target.endpoint.rstrip("/")
        self._identity = target.identity
        self._user_agent = target.user_agent
        self._retry = target.retry
        self._sandbox = target.sandbox
        self._call_timeout = target.call_timeout
        self._sender = sender
        self._tokens = tokens.access
        self._restricted = tokens.restricted
        self._limiter = limiter
        self._clock = clock

    def __enter__(self) -> Self:
        """Return the transport itself; leaving the block closes it."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close the transport."""
        self.close()

    def close(self) -> None:
        """Release the connections to the endpoint and to Login with Amazon.

        Call it once the last call has returned. Transports built on the same sender and token
        source (the Restricted Data Token path does that) are closed with it.
        """
        self._sender.close()
        self._tokens.close()

    def call(self, request: OperationRequest) -> RawResponse:
        """Send ``request`` and return its 2xx answer.

        Args:
            request: The encoded call.

        Returns:
            The 2xx answer.

        Raises:
            AuthenticationError: The call was refused twice (the second time with a fresh token), or
                LWA refused the credentials.
            ThrottledError: Still throttled after every retry (the SP-API, or LWA's token request).
            ApiError: Any other error status (of the call, or of a token request after every retry).
            lib_amazon_api.domain.errors.CallTimeoutError: The next wait, retry or exchange would
                overrun the call's budget (the failure about to be retried is its cause).
            lib_amazon_api.domain.errors.RequestTimeoutError: No answer within the deadline.
            NetworkError: The connection failed, or the answer's content-encoding did not decode
                (for an idempotent method, or a token request: on every attempt).
            SandboxOnlyOperationError: The operation is sandbox-only and this transport is not.
        """
        if request.spec.sandbox_only and not self._sandbox:
            raise SandboxOnlyOperationError(operation=request.spec.operation_id)
        with call_budget(self._clock, operation=request.spec.operation_id, seconds=self._call_timeout) as budget:
            return self._call_within(request, budget)

    def _call_within(self, request: OperationRequest, budget: CallBudget) -> RawResponse:
        attempts = _Attempts()
        while True:
            try:
                response = self._send_once(request, budget, attempts)
            except _TokenUnavailableError as failed:
                if self._backoff(attempts, budget, cause=failed.error):
                    continue
                raise failed.error from None
            except NetworkError as exc:
                # A dropped or refused connection carried no answer, so an idempotent call is
                # safe to send again; a timeout (RequestTimeoutError) is not: it spent the budget.
                attempts.sent += 1
                if request.spec.idempotent and self._backoff(attempts, budget, cause=exc):
                    continue
                raise
            attempts.sent += 1
            if is_success(response.status):
                return response
            self._handle_failure(request, response, attempts, budget)

    def _send_once(self, request: OperationRequest, budget: CallBudget, attempts: _Attempts) -> RawResponse:
        spec = request.spec
        self._limiter.acquire(self._identity, spec, budget=budget)
        try:
            sent = attempts.token = self._token(spec, path=request.path)
            # A token request, or the wait for another caller's, may have used up what was left.
            budget.ensure_left(operation=spec.operation_id)
        except Exception:
            # Nothing went to the SP-API host, so Amazon counted nothing: a retry must not wait
            # for a token this attempt never used.
            self._limiter.give_back(self._identity, spec)
            raise
        headers = {
            **request.headers,
            "x-amz-access-token": sent.token.value,
            "x-amz-date": self._clock.now().strftime(_DATE_FORMAT),
            "user-agent": self._user_agent,
            "accept": spec.accept,
        }
        if request.body is not None:
            headers["content-type"] = "application/json"
        http_request = HttpRequest(method=spec.method, url=self._endpoint + request.path, headers=headers, body=request.body, query=request.query)
        response = self._sender.send(http_request, operation=spec.operation_id)
        self._limiter.observe_rate(self._identity, spec, response.header("x-amzn-ratelimit-limit"))
        return response

    def _token(self, spec: OperationSpec, *, path: str) -> _SentToken:
        """Return the Restricted Data Token of ``spec`` when it needs one, else the access token.

        Raises:
            _TokenUnavailableError: A token request failed in a way worth asking again.
        """
        if self._restricted is not None:
            try:
                restricted = self._restricted.token_for(spec, path=path)
            except (NetworkError, ApiError) as exc:
                # Its own access-token request was retried by the Tokens API's transport already.
                if _sent_again(exc) and exc.operation != LWA_OPERATION:
                    raise _TokenUnavailableError(exc) from exc
                raise
            if restricted is not None:
                return _SentToken(token=restricted, restricted=True)
        try:
            return _SentToken(token=self._tokens.access_token(), restricted=False)
        except (NetworkError, ApiError) as exc:
            if _sent_again(exc):
                raise _TokenUnavailableError(exc) from exc
            raise

    def _handle_failure(self, request: OperationRequest, response: RawResponse, attempts: _Attempts, budget: CallBudget) -> None:
        """Return when the call should be sent again; raise otherwise."""
        spec = request.spec
        errors = _errors(response.body)
        request_id = response.header("x-amzn-requestid")
        if response.status in _AUTH_STATUSES:
            if attempts.auth_retried:
                # The second refusal met a token fetched for this call; dropping it again would only
                # cost every process sharing the cache another token request.
                raise AuthenticationError.refused_twice(operation=spec.operation_id, status=response.status, errors=errors)
            attempts.auth_retried = True
            if self._renewed(request, attempts):
                return
            raise AuthenticationError.refused_again(operation=spec.operation_id, status=response.status, errors=errors)
        if response.status == HTTPStatus.TOO_MANY_REQUESTS:
            self._limiter.throttled(self._identity, spec)
            throttled = ThrottledError(operation=spec.operation_id, attempts=attempts.sent, errors=errors, request_id=request_id)
            if self._backoff(attempts, budget, cause=throttled):
                return
            raise throttled
        failure = ApiError(status=response.status, operation=spec.operation_id, errors=errors, request_id=request_id)
        if is_server_error(response.status) and spec.idempotent and self._backoff(attempts, budget, cause=failure):
            return
        raise failure

    def _renewed(self, request: OperationRequest, attempts: _Attempts) -> bool:
        """Drop the refused token so the next attempt gets another; return False when renewing cannot help.

        An expired token is refused with 403 too, so a refusal renews the token it was sent with,
        once: a refused Restricted Data Token is requested again, a refused access token is
        replaced unless it was itself fetched after a refusal (:meth:`AccessTokenSource.can_renew`).
        """
        sent = attempts.token
        if sent is None:
            return False
        if sent.restricted and self._restricted is not None:
            self._restricted.invalidate(request.spec, path=request.path, refused=sent.token)
            return True
        if not self._tokens.can_renew(sent.token):
            return False
        self._tokens.invalidate(sent.token)
        return True

    def _backoff(self, attempts: _Attempts, budget: CallBudget, *, cause: Exception) -> bool:
        """Sleep before the next retry and return True, or return False when none is left.

        Raises:
            lib_amazon_api.domain.errors.CallTimeoutError: The backoff would reach the end of
                ``budget``; raised from ``cause``, without sleeping.
        """
        if attempts.retries >= self._retry.max_retries:
            return False
        retry = attempts.retries + 1
        wait = self._retry.wait(retry)
        try:
            budget.allow_wait(wait, reason=f"the {wait:g} second backoff before retry {retry}")
        except CallTimeoutError as exhausted:
            raise exhausted from cause
        attempts.retries = retry
        self._clock.sleep(wait)
        return True
