"""Domain types: errors, credentials, marketplaces and the token bucket."""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest

from lib_amazon_api.domain import (
    MARKETPLACES,
    AccessToken,
    ApiError,
    ApiErrorDetail,
    AuthenticationError,
    GrantlessScope,
    LwaCredentials,
    RateLimitSpec,
    RateSource,
    Region,
    RequestTimeoutError,
    ThrottledError,
    TokenBucket,
    resolve_marketplace,
)

SECRET = "client-secret-value"
REFRESH = "Atzr|refresh-token-value"


@pytest.mark.os_agnostic
def test_credentials_never_show_a_secret_in_repr_or_str() -> None:
    creds = LwaCredentials(client_id="amzn1.application-oa2-client.x", client_secret=SECRET, refresh_token=REFRESH)

    for text in (repr(creds), str(creds), f"{creds}", repr([creds])):
        assert SECRET not in text
        assert REFRESH not in text
        assert "amzn1.application-oa2-client.x" in text


@pytest.mark.os_agnostic
def test_an_access_token_never_shows_its_value() -> None:
    token = AccessToken(value="Atza|access", expires_at=datetime(2026, 1, 1, tzinfo=UTC))

    assert "Atza|access" not in repr(token)
    assert "Atza|access" not in str(token)


@pytest.mark.os_agnostic
def test_credentials_compare_by_value() -> None:
    first = LwaCredentials(client_id="c", client_secret="s", refresh_token="r")

    assert first == LwaCredentials(client_id="c", client_secret="s", refresh_token="r")
    assert first != LwaCredentials(client_id="c", client_secret="s", refresh_token="other")
    assert len({first, LwaCredentials(client_id="c", client_secret="s", refresh_token="r")}) == 1


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("client_id", "secret", "refresh"), [("", "s", None), ("c", "", None), ("c", "s", "")])
def test_incomplete_credentials_are_refused(client_id: str, secret: str, refresh: str | None) -> None:
    with pytest.raises(ValueError, match=r"LWA credentials|refresh_token"):
        LwaCredentials(client_id=client_id, client_secret=secret, refresh_token=refresh)


@pytest.mark.os_agnostic
def test_the_cache_identity_separates_grants_without_holding_a_secret() -> None:
    creds = LwaCredentials(client_id="c", client_secret=SECRET, refresh_token=REFRESH)
    other = LwaCredentials(client_id="c", client_secret=SECRET, refresh_token="Atzr|another")

    refresh_key = creds.cache_identity(None)

    assert refresh_key != other.cache_identity(None)
    assert refresh_key != creds.cache_identity(GrantlessScope.NOTIFICATIONS)
    assert REFRESH not in refresh_key
    assert SECRET not in refresh_key


@pytest.mark.os_agnostic
def test_an_api_error_names_the_operation_status_and_first_error() -> None:
    errors = (ApiErrorDetail("InvalidInput", "bad asin"), ApiErrorDetail("Other", "x"), ApiErrorDetail("Third", "y"))

    err = ApiError(status=400, operation="getCatalogItem", errors=errors, request_id="rid")

    assert str(err) == "getCatalogItem answered HTTP 400: InvalidInput: bad asin (+2 more)"
    assert (err.status, err.request_id, err.errors) == (400, "rid", errors)


@pytest.mark.os_agnostic
def test_an_api_error_without_details_says_so() -> None:
    assert str(ApiError(status=500, operation="op")) == "op answered HTTP 500: no error details"


@pytest.mark.os_agnostic
def test_a_throttled_error_is_an_api_error_with_status_429() -> None:
    err = ThrottledError(operation="op", attempts=4)

    assert isinstance(err, ApiError)
    assert (err.status, err.attempts) == (429, 4)


@pytest.mark.os_agnostic
def test_a_timeout_is_caught_by_the_builtin_timeout_error() -> None:
    with pytest.raises(TimeoutError, match=r"within 2\.5 seconds"):
        raise RequestTimeoutError(operation="op", timeout=2.5)


@pytest.mark.os_agnostic
def test_an_authentication_error_keeps_status_and_errors() -> None:
    err = AuthenticationError("refused", status=401, errors=(ApiErrorDetail("Unauthorized", "no"),))

    assert (err.status, err.errors[0].code) == (401, "Unauthorized")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("region", "sandbox", "url"),
    [
        (Region.NA, False, "https://sellingpartnerapi-na.amazon.com"),
        (Region.EU, True, "https://sandbox.sellingpartnerapi-eu.amazon.com"),
        (Region.FE, False, "https://sellingpartnerapi-fe.amazon.com"),
    ],
)
def test_each_region_has_a_production_and_a_sandbox_host(region: Region, sandbox: bool, url: str) -> None:
    assert region.endpoint(sandbox=sandbox) == url


@pytest.mark.os_agnostic
def test_marketplaces_resolve_by_code_or_id() -> None:
    assert resolve_marketplace("de").marketplace_id == "A1PA6795UKMFR9"
    assert resolve_marketplace(" DE ").region is Region.EU
    assert resolve_marketplace("ATVPDKIKX0DER").code == "US"


@pytest.mark.os_agnostic
def test_an_unknown_marketplace_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown marketplace 'XX'"):
        resolve_marketplace("XX")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("code", "marketplace_id"),
    [
        ("DE-NONAMAZON", "A38D8NSA03LJTC"),
        ("FR-NONAMAZON", "A1ZFFQZ3HTUKT9"),
        ("IT-NONAMAZON", "A62U237T8HV6N"),
        ("ES-NONAMAZON", "AFQLKURYRPEL8"),
        ("UK-NONAMAZON", "AZMDEXL2RVFNN"),
    ],
)
def test_a_non_amazon_marketplace_resolves_by_its_code_and_its_id_in_the_eu_region(code: str, marketplace_id: str) -> None:
    by_code = resolve_marketplace(code.lower())
    by_id = resolve_marketplace(marketplace_id)

    assert (by_code.marketplace_id, by_id.code, by_id.region) == (marketplace_id, code, Region.EU)


@pytest.mark.os_agnostic
def test_the_marketplace_table_has_unique_codes_and_ids() -> None:
    assert len({m.code for m in MARKETPLACES}) == len(MARKETPLACES)
    assert len({m.marketplace_id for m in MARKETPLACES}) == len(MARKETPLACES)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("rate", "burst"), [(0.0, 1), (-1.0, 1), (math.inf, 1), (math.nan, 1), (1.0, 0)])
def test_a_rate_limit_needs_a_positive_finite_rate_and_a_burst(rate: float, burst: int) -> None:
    with pytest.raises(ValueError, match=r"rate|burst"):
        RateLimitSpec(rate=rate, burst=burst, source=RateSource.MODEL)
    with pytest.raises(ValueError, match=r"rate|burst"):
        TokenBucket.full(rate=rate, burst=burst, now=0.0)


@pytest.mark.os_agnostic
def test_a_full_bucket_gives_its_burst_then_tells_how_long_to_wait() -> None:
    bucket = TokenBucket.full(rate=0.5, burst=3, now=10.0)

    waits: list[float] = []
    for _ in range(3):
        waits.append(bucket.available_in(now=10.0))
        bucket = bucket.taken(now=10.0)

    assert waits == [0.0, 0.0, 0.0]
    assert bucket.available_in(now=10.0) == pytest.approx(2.0)
    assert bucket.available_in(now=11.0) == pytest.approx(1.0)
    assert bucket.available_in(now=12.0) == 0.0


@pytest.mark.os_agnostic
def test_a_bucket_never_holds_more_than_its_burst() -> None:
    bucket = TokenBucket.full(rate=10.0, burst=2, now=0.0)

    bucket = bucket.taken(now=1000.0).taken(now=1000.0)

    assert bucket.available_in(now=1000.0) == pytest.approx(0.1)


@pytest.mark.os_agnostic
def test_a_new_rate_applies_from_now_on() -> None:
    bucket = TokenBucket.full(rate=1.0, burst=1, now=0.0).taken(now=0.0)

    bucket = bucket.with_rate(4.0, now=0.0)

    assert bucket.rate == 4.0
    assert bucket.available_in(now=0.0) == pytest.approx(0.25)


@pytest.mark.os_agnostic
def test_a_drained_bucket_starts_refilling_from_empty() -> None:
    bucket = TokenBucket.full(rate=2.0, burst=5, now=0.0)

    bucket = bucket.drained(now=0.0)

    assert bucket.burst == 5
    assert bucket.available_in(now=0.0) == pytest.approx(0.5)
    assert bucket.available_in(now=0.5) == 0.0


@pytest.mark.os_agnostic
def test_a_clock_going_backwards_adds_no_tokens() -> None:
    bucket = TokenBucket.full(rate=1.0, burst=1, now=100.0).taken(now=100.0)

    assert bucket.available_in(now=50.0) == pytest.approx(1.0)


@pytest.mark.os_agnostic
def test_an_empty_bucket_refuses_to_give_a_token() -> None:
    bucket = TokenBucket.full(rate=1.0, burst=1, now=0.0).taken(now=0.0)

    with pytest.raises(ValueError, match=r"^no token is available for 0\.5 more seconds$"):
        bucket.taken(now=0.5)


@pytest.mark.os_agnostic
def test_a_bucket_is_a_value_every_change_leaves_the_old_one_as_it_was() -> None:
    bucket = TokenBucket.full(rate=1.0, burst=2, now=0.0)

    bucket.taken(now=0.0)
    bucket.drained(now=0.0)
    bucket.with_rate(5.0, now=0.0)

    assert bucket == TokenBucket(rate=1.0, burst=2, tokens=2.0, stamp=0.0)


@pytest.mark.os_agnostic
def test_a_token_given_back_is_available_again_but_never_above_the_burst() -> None:
    empty = TokenBucket.full(rate=1.0, burst=2, now=0.0).taken(now=0.0).taken(now=0.0)

    assert empty.given_back(now=0.0).available_in(now=0.0) == 0.0
    assert TokenBucket.full(rate=1.0, burst=2, now=0.0).given_back(now=0.0).tokens == 2.0
