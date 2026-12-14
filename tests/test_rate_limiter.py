"""The rate limiter's own rules: which answer headers it believes, and the buckets it keeps."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sp_api_fakes import FakeClock

from lib_amazon_api.adapters.lwa import LWA_OPERATION
from lib_amazon_api.adapters.rate_limiter import MAX_OBSERVED_RATE, CallerIdentity, RateLimiter, parse_rate_header
from lib_amazon_api.adapters.sp_api_transport import RetryPolicy, SpApiTransport, TokenSources, TransportTarget
from lib_amazon_api.application.operations import HttpRequest, OperationRequest, OperationSpec, RawResponse
from lib_amazon_api.domain import AccessToken, NetworkError, RateLimitSpec, RateSource

# Arabic-Indic digits one and zero, which float() reads as 10.
_ARABIC_INDIC_TEN = chr(0x0661) + chr(0x0660)

SELLER = CallerIdentity(application="app", partner="SELLER1", region="EU")
# One call a minute, burst 1: a token taken and not given back costs the next call a minute.
SLOW_GET = OperationSpec(
    api="test_api",
    operation_id="getSlowThing",
    method="GET",
    path="/slow",
    rate_limit=RateLimitSpec(rate=1 / 60, burst=1, source=RateSource.MODEL),
)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("header", ["2.0", "0.0167", "5", " 0.5 ", "500.0"])
def test_a_plain_decimal_rate_header_is_read(header: str) -> None:
    assert parse_rate_header(header) == float(header)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "header",
    ["1_000", _ARABIC_INDIC_TEN, "1e300", "1e2", "+2", "-2", ".5", "2.", "0x10", "inf", "", "1234567.0", "2.0\n"],
)
def test_a_rate_header_that_is_not_a_plain_decimal_is_ignored(header: str) -> None:
    assert parse_rate_header(header) is None


@pytest.mark.os_agnostic
def test_a_rate_header_above_the_ceiling_is_ignored() -> None:
    assert parse_rate_header(str(MAX_OBSERVED_RATE)) == MAX_OBSERVED_RATE
    assert parse_rate_header(f"{MAX_OBSERVED_RATE + 0.5}") is None


class _AnsweringSender:
    """An HttpSender that answers every request with 200 and records the operations."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def close(self) -> None:
        """Nothing to release."""

    def send(self, request: HttpRequest, *, operation: str) -> RawResponse:
        del request
        self.sent.append(operation)
        return RawResponse(status=200, headers={}, body=b"{}")


class _TokensFailingFirst:
    """An AccessTokenSource whose first ``failures`` token requests fail with a dropped connection."""

    def __init__(self, clock: FakeClock, *, failures: int) -> None:
        self._clock = clock
        self._failures = failures

    def access_token(self) -> AccessToken:
        if self._failures:
            self._failures -= 1
            raise NetworkError(operation=LWA_OPERATION, reason="ConnectError")
        return AccessToken(value="Atza|token", expires_at=self._clock.now() + timedelta(hours=1))

    def can_renew(self, refused: AccessToken) -> bool:
        del refused
        return True

    def invalidate(self, refused: AccessToken) -> None:
        del refused

    def close(self) -> None:
        """Nothing to release."""


@pytest.mark.os_agnostic
@pytest.mark.parametrize("failures", [1, 2])
def test_a_failed_token_request_gives_the_rate_limiter_token_back(failures: int) -> None:
    clock = FakeClock()
    sender = _AnsweringSender()
    target = TransportTarget(
        endpoint="https://sp.example",
        identity=SELLER,
        user_agent="ua",
        retry=RetryPolicy(max_retries=4, backoff_base=1.0, backoff_cap=30.0, jitter=lambda: 0.0),
        call_timeout=600.0,
    )
    transport = SpApiTransport(
        target=target, sender=sender, tokens=TokenSources(access=_TokensFailingFirst(clock, failures=failures)), limiter=RateLimiter(clock=clock), clock=clock
    )

    transport.call(OperationRequest(spec=SLOW_GET, path="/slow"))

    # Only the backoffs: nothing reached the SP-API before the call that went, so the limiter
    # had no reason to make a retry wait the minute the operation's rate asks between calls.
    assert (sender.sent, clock.sleeps) == (["getSlowThing"], [0.5, 1.0][:failures])
