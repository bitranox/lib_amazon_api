"""``[amazon.rate_limit]``: the switch, the share and the per-operation overrides of the rate limiter.

The limiter tests drive a :class:`RateLimiter` with a fake clock; the transport tests build the
transport from settings with the process-wide limiter, so they show each key reaches it. Each of
those uses its own seller id: the process-wide limiter keeps its buckets for the whole run.
"""

from __future__ import annotations

import time
from http import HTTPMethod
from typing import TYPE_CHECKING, Any

import pytest
from sp_api_fakes import FakeClock, FakeServer, Recorded, Reply, local_overrides, make_settings, running_server

from lib_amazon_api.adapters.rate_limiter import CallerIdentity, RateLimiter
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.apis.shipping_v2 import client as shipping_client
from lib_amazon_api.application.operations import OperationSpec
from lib_amazon_api.composition import create_transport, shared_rate_limiter
from lib_amazon_api.config import ConfigurationError, RateLimitSettings, settings_from_section
from lib_amazon_api.domain import OperationKey, RateLimitSpec, RatePlan, RatePolicy, RateSource, parse_operation_key

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lib_amazon_api.config import AmazonSettings

IDENTITY = CallerIdentity(application="app", partner="SELLER1", region="EU")
SPEC = OperationSpec(
    api="orders_v0",
    operation_id="getOrder",
    method=HTTPMethod.GET,
    path="/o",
    rate_limit=RateLimitSpec(rate=2.0, burst=4, source=RateSource.MODEL),
)
CATALOG = OperationSpec(
    api="catalog_items_2022_04_01",
    operation_id="getCatalogItem",
    method=HTTPMethod.GET,
    path="/catalog/2022-04-01/items/{asin}",
    rate_limit=RateLimitSpec(rate=2.0, burst=2, source=RateSource.MODEL, application_rate=250.0),
)


def _policy(*, enabled: bool = True, share: float = 1.0, overrides: dict[str, RatePlan] | None = None) -> RatePolicy:
    chosen = overrides or {}
    return RatePolicy(enabled=enabled, share=share, overrides=tuple((parse_operation_key(key), chosen[key]) for key in sorted(chosen)))


def _waits(limiter: RateLimiter, count: int) -> list[float]:
    return [limiter.acquire(IDENTITY, spec=SPEC) for _ in range(count)]


# The limiter under a policy.


@pytest.mark.os_agnostic
def test_a_share_cuts_the_rate_and_the_burst() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock=clock, policy=_policy(share=0.5))

    # Burst 4 * 0.5 = 2 calls at once, then one every 1 / (2.0 * 0.5) = 1 second.
    assert _waits(limiter, 3) == [0.0, 0.0, 1.0]
    assert limiter.rate_of(IDENTITY, spec=SPEC) == 1.0


@pytest.mark.os_agnostic
def test_a_share_keeps_a_burst_of_at_least_one() -> None:
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(share=0.1))

    assert _waits(limiter, 2) == [0.0, 5.0]


@pytest.mark.os_agnostic
def test_a_share_rounds_the_burst_down() -> None:
    # Burst 3 * 0.5 = 1.5 is one call at once, not two.
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(share=0.5, overrides={"orders_v0.getOrder": RatePlan(rate=2.0, burst=3)}))

    assert _waits(limiter, 2) == [0.0, 1.0]


@pytest.mark.os_agnostic
def test_an_override_replaces_the_rate_and_burst_and_the_share_still_applies() -> None:
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(share=0.5, overrides={"orders_v0.getOrder": RatePlan(rate=8.0, burst=6)}))

    assert _waits(limiter, 4) == [0.0, 0.0, 0.0, 0.25]


@pytest.mark.os_agnostic
def test_an_override_of_another_api_leaves_the_operation_alone() -> None:
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(overrides={"orders_2026_01_01.getOrder": RatePlan(rate=8.0, burst=6)}))

    assert _waits(limiter, 5) == [0.0, 0.0, 0.0, 0.0, 0.5]


@pytest.mark.os_agnostic
def test_an_answer_header_moves_the_rate_cut_to_the_share() -> None:
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(share=0.5))
    limiter.acquire(IDENTITY, spec=SPEC)

    limiter.observe_rate(IDENTITY, spec=SPEC, header="10.0")

    assert limiter.rate_of(IDENTITY, spec=SPEC) == 5.0


@pytest.mark.os_agnostic
def test_an_answer_header_does_not_move_an_overridden_operation() -> None:
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(overrides={"orders_v0.getOrder": RatePlan(rate=8.0, burst=6)}))
    limiter.acquire(IDENTITY, spec=SPEC)

    limiter.observe_rate(IDENTITY, spec=SPEC, header="0.5")

    assert limiter.rate_of(IDENTITY, spec=SPEC) == 8.0


@pytest.mark.os_agnostic
def test_an_override_applies_in_the_sandbox_too() -> None:
    limiter = RateLimiter(clock=FakeClock(), sandbox=True, policy=_policy(overrides={"orders_v0.getOrder": RatePlan(rate=1.0, burst=1)}))

    assert _waits(limiter, 2) == [0.0, 1.0]


# An operation Amazon also limits per application (Catalog Items v0: 1 per second per selling
# partner, 1 per second across all of them).
CAPPED = OperationSpec(
    api="catalog_items_v0",
    operation_id="listCatalogCategories",
    method=HTTPMethod.GET,
    path="/catalog/v0/categories",
    rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.OVERRIDE, application_rate=1.0),
)
OTHER_SELLER = CallerIdentity(application="app", partner="SELLER2", region="EU")


@pytest.mark.os_agnostic
def test_an_override_above_the_application_rate_sets_the_pace() -> None:
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(overrides={"catalog_items_v0.listCatalogCategories": RatePlan(rate=5.0, burst=5)}))

    # Burst 5 at once, then one every 1 / 5 seconds: the application-wide bucket follows the override.
    assert [limiter.acquire(IDENTITY, spec=CAPPED) for _ in range(6)] == [0.0, 0.0, 0.0, 0.0, 0.0, pytest.approx(0.2)]


@pytest.mark.os_agnostic
def test_a_raised_application_bucket_is_still_shared_by_every_selling_partner() -> None:
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(overrides={"catalog_items_v0.listCatalogCategories": RatePlan(rate=5.0, burst=5)}))
    for _ in range(5):
        limiter.acquire(IDENTITY, spec=CAPPED)

    # The other seller's own bucket is full, the application's is empty.
    assert limiter.acquire(OTHER_SELLER, spec=CAPPED) == pytest.approx(0.2)


@pytest.mark.os_agnostic
def test_an_override_below_the_application_rate_leaves_it_to_the_other_selling_partners() -> None:
    lowered = OperationSpec(
        api="catalog_items_v0",
        operation_id="listCatalogCategories",
        method=HTTPMethod.GET,
        path="/catalog/v0/categories",
        rate_limit=RateLimitSpec(rate=2.0, burst=2, source=RateSource.OVERRIDE, application_rate=2.0),
    )
    limiter = RateLimiter(clock=FakeClock(), policy=_policy(overrides={"catalog_items_v0.listCatalogCategories": RatePlan(rate=0.5, burst=1)}))

    # Lowered to the override, the application's burst of 2 would make the second seller wait.
    assert [limiter.acquire(IDENTITY, spec=lowered), limiter.acquire(OTHER_SELLER, spec=lowered)] == [0.0, 0.0]


@pytest.mark.os_agnostic
def test_without_an_override_the_application_rate_holds_every_selling_partner_back() -> None:
    limiter = RateLimiter(clock=FakeClock())
    limiter.acquire(IDENTITY, spec=CAPPED)

    assert limiter.acquire(OTHER_SELLER, spec=CAPPED) == 1.0


@pytest.mark.os_agnostic
def test_a_disabled_limiter_never_waits() -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock=clock, policy=_policy(enabled=False))

    assert _waits(limiter, 10) == [0.0] * 10
    assert clock.sleeps == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("share", [0.0, -0.5, 1.5, float("nan"), float("inf")], ids=["zero", "negative", "above-one", "nan", "inf"])
def test_a_policy_refuses_a_share_outside_its_range(share: float) -> None:
    with pytest.raises(ValueError, match="share must be above 0 and at most 1"):
        _policy(share=share)


# The settings and the transport built from them.


@pytest.mark.os_agnostic
def test_the_settings_become_the_policy_sorted_by_key() -> None:
    settings = RateLimitSettings.model_validate(
        {
            "enabled": False,
            "share": 0.25,
            "overrides": {"orders_v0.getOrders": {"rate": 0.5, "burst": 30}, "catalog_items_2022_04_01.getCatalogItem": {"rate": 5, "burst": 5}},
        }
    )

    assert settings.policy == RatePolicy(
        enabled=False,
        share=0.25,
        overrides=(
            (parse_operation_key("catalog_items_2022_04_01.getCatalogItem"), RatePlan(rate=5.0, burst=5)),
            (parse_operation_key("orders_v0.getOrders"), RatePlan(rate=0.5, burst=30)),
        ),
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "section",
    [
        {"share": 0},
        {"share": 2},
        {"overrides": {"getOrder": {"rate": 1, "burst": 1}}},
        {"overrides": {"orders_v0.getOrder": {"rate": 0, "burst": 1}}},
        {"overrides": {"orders_v0.getOrder": {"rate": 1001, "burst": 1}}},
        {"overrides": {"orders_v0.getOrder": {"rate": 1, "burst": 0}}},
        {"overrides": {"orders_v0.getOrder": {"rate": 1, "burst": 1001}}},
        {"overrides": {"orders_v0.getOrder": {"rate": 1}}},
    ],
    ids=["share-zero", "share-two", "bare-operation-id", "rate-zero", "rate-too-high", "burst-zero", "burst-too-high", "burst-missing"],
)
def test_the_settings_refuse_a_value_outside_its_bounds(section: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="rate_limit"):
        make_settings(rate_limit=section)


_LWA_ANSWER = b'{"access_token": "Atza|token", "token_type": "bearer", "expires_in": 3600}'


def _answer(request: Recorded) -> Reply:
    return Reply(body=_LWA_ANSWER if request.path == "/auth/o2/token" else b"{}")


@pytest.fixture
def sp() -> Iterator[FakeServer]:
    with running_server(_answer) as server:
        yield server


def _settings(seller: str, **rate_limit: Any) -> AmazonSettings:
    return make_settings(seller_id=seller, rate_limit=rate_limit, http={"request_timeout": 5.0, "lwa_timeout": 5.0, "max_retries": 0, "call_timeout": 5.0})


def _catalog(sp: FakeServer, settings: AmazonSettings) -> CatalogItems20220401Client:
    # limiter=None: the process-wide limiter of the settings' policy, as in production.
    return CatalogItems20220401Client(sp.owns(create_transport(settings, overrides=local_overrides(sp, sp, FakeClock(), limiter=None))))


def _identity(settings: AmazonSettings) -> CallerIdentity:
    return CallerIdentity(application=settings.credentials().client_id, partner=settings.partner(None), region="EU")


@pytest.mark.os_agnostic
def test_the_share_reaches_the_process_wide_limiter(sp: FakeServer) -> None:
    settings = _settings("SHARE-SELLER", share=0.5)

    _catalog(sp, settings).get_catalog_item(asin="A", marketplace_ids=["X"])

    assert shared_rate_limiter(sandbox=False, policy=settings.rate_limit.policy).rate_of(_identity(settings), spec=CATALOG) == 1.0


@pytest.mark.os_agnostic
def test_an_override_reaches_the_process_wide_limiter(sp: FakeServer) -> None:
    settings = _settings("OVERRIDE-SELLER", overrides={"catalog_items_2022_04_01.getCatalogItem": {"rate": 7.0, "burst": 3}})

    _catalog(sp, settings).get_catalog_item(asin="A", marketplace_ids=["X"])

    assert shared_rate_limiter(sandbox=False, policy=settings.rate_limit.policy).rate_of(_identity(settings), spec=CATALOG) == 7.0


@pytest.mark.os_agnostic
def test_a_disabled_limiter_lets_calls_go_that_the_override_would_hold_back(sp: FakeServer) -> None:
    # Enabled, the second call would wait 100 seconds, and the 5 second call budget refuses that.
    settings = _settings("DISABLED-SELLER", enabled=False, overrides={"catalog_items_2022_04_01.getCatalogItem": {"rate": 0.01, "burst": 1}})
    catalog = _catalog(sp, settings)

    started = time.perf_counter()
    for _ in range(3):
        catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

    assert time.perf_counter() - started < 5
    assert len([request for request in sp.requests if request.path.startswith("/catalog/")]) == 3


@pytest.mark.os_agnostic
@pytest.mark.parametrize("key", ["orders_v0.getNothing", "no_such_api.getOrder"], ids=["unknown-operation", "unknown-api"])
def test_an_override_that_names_no_operation_stops_the_transport(sp: FakeServer, key: str) -> None:
    settings = _settings("UNKNOWN-SELLER", overrides={key: {"rate": 1.0, "burst": 1}})

    with pytest.raises(ConfigurationError, match=rf"^\[amazon\.rate_limit\] overrides: '{key}' names no operation of a generated client"):
        create_transport(settings, overrides=local_overrides(sp, sp, FakeClock(), limiter=None))


# An override for one HTTP method of an operationId that has two (shippingV2 linkCarrierAccount).


def _generated_spec(method: str) -> OperationSpec:
    """Return the generated spec of shippingV2 linkCarrierAccount for ``method``, as the client sends it."""
    specs = [value for value in vars(shipping_client).values() if isinstance(value, OperationSpec) and value.operation_id == "linkCarrierAccount"]
    return next(spec for spec in specs if spec.method == method)


LINK_PUT = _generated_spec("PUT")  # rate 80, burst 100
LINK_POST = _generated_spec("POST")  # rate 5, burst 10


def _rates(overrides: dict[str, Any]) -> tuple[float | None, float | None]:
    """Return the rates the PUT and the POST of linkCarrierAccount get under ``overrides``."""
    limiter = RateLimiter(clock=FakeClock(), policy=RateLimitSettings.model_validate({"overrides": overrides}).policy)
    limiter.acquire(IDENTITY, spec=LINK_PUT)
    limiter.acquire(IDENTITY, spec=LINK_POST)
    return limiter.rate_of(IDENTITY, spec=LINK_PUT), limiter.rate_of(IDENTITY, spec=LINK_POST)


@pytest.mark.os_agnostic
def test_an_override_naming_a_method_leaves_the_other_method_at_its_own_rate() -> None:
    assert _rates({"shipping_v2.linkCarrierAccount.POST": {"rate": 10, "burst": 10}}) == (80.0, 10.0)


@pytest.mark.os_agnostic
def test_an_override_naming_no_method_applies_to_every_method_of_the_operation() -> None:
    assert _rates({"shipping_v2.linkCarrierAccount": {"rate": 10, "burst": 10}}) == (10.0, 10.0)


@pytest.mark.os_agnostic
def test_an_override_naming_the_method_wins_over_the_one_naming_none() -> None:
    overrides = {"shipping_v2.linkCarrierAccount": {"rate": 10, "burst": 10}, "shipping_v2.linkCarrierAccount.PUT": {"rate": 40, "burst": 40}}

    assert _rates(overrides) == (40.0, 10.0)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("method", ["FETCH", "post", "HEAD"])
def test_an_override_naming_an_unknown_method_is_refused_naming_the_key(method: str) -> None:
    key = f"shipping_v2.linkCarrierAccount.{method}"

    with pytest.raises(ConfigurationError, match=rf"'{key}' names the HTTP method '{method}'"):
        settings_from_section({"region": "EU", "rate_limit": {"overrides": {key: {"rate": 1, "burst": 1}}}})


@pytest.mark.os_agnostic
def test_an_override_naming_a_method_the_operation_lacks_stops_the_transport(sp: FakeServer) -> None:
    settings = _settings("METHOD-SELLER", overrides={"orders_v0.getOrder.POST": {"rate": 1.0, "burst": 1}})

    with pytest.raises(ConfigurationError, match=r"'orders_v0.getOrder.POST' names no operation of a generated client"):
        create_transport(settings, overrides=local_overrides(sp, sp, FakeClock(), limiter=None))


# Keys built by hand: a key that can never match is refused, not silently ignored.

_FOUR_PER_SECOND = RatePlan(rate=4.0, burst=6)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("method", [HTTPMethod.HEAD, HTTPMethod.OPTIONS, HTTPMethod.CONNECT])
def test_an_override_key_built_by_hand_refuses_a_method_the_configuration_refuses(method: HTTPMethod) -> None:
    key = OperationKey(api="orders_v0", operation_id="getOrder", method=method)

    with pytest.raises(ValueError, match=rf"^key 'orders_v0.getOrder.{method}' names the HTTP method '{method}'; write one of DELETE, GET, PATCH, POST, PUT$"):
        RatePolicy(enabled=True, share=1.0, overrides=((key, _FOUR_PER_SECOND),))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("method", ["GET", "get", "FETCH", ""])
def test_an_override_key_built_by_hand_refuses_a_method_given_as_text(method: str) -> None:
    untyped: Any = method

    with pytest.raises(
        TypeError, match=rf"^key 'orders_v0.getOrder.{method}': the method '{method}' is a str; pass an http.HTTPMethod, for example HTTPMethod.GET$"
    ):
        OperationKey(api="orders_v0", operation_id="getOrder", method=untyped)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("api", "operation_id"), [("", "getOrder"), ("orders_v0", "")])
def test_an_override_key_built_by_hand_refuses_an_empty_name(api: str, operation_id: str) -> None:
    with pytest.raises(ValueError, match=r"^an operation key needs an api and an operation id, got "):
        OperationKey(api=api, operation_id=operation_id)


@pytest.mark.os_agnostic
def test_a_policy_refuses_a_text_key_naming_what_to_pass() -> None:
    overrides: Any = (("orders_v0.getOrder", _FOUR_PER_SECOND),)

    expected = r"^override key 'orders_v0.getOrder' is a str; pass an OperationKey, for example parse_operation_key\('orders_v0.getOrder'\)$"

    with pytest.raises(TypeError, match=expected):
        RatePolicy(enabled=True, share=1.0, overrides=overrides)


@pytest.mark.os_agnostic
def test_a_policy_takes_one_override_without_a_method_and_one_naming_a_method() -> None:
    plain, post = parse_operation_key("shipping_v2.linkCarrierAccount"), parse_operation_key("shipping_v2.linkCarrierAccount.POST")
    policy = RatePolicy(enabled=True, share=1.0, overrides=((plain, RatePlan(rate=10.0, burst=10)), (post, _FOUR_PER_SECOND)))

    assert policy.override_for(parse_operation_key("shipping_v2.linkCarrierAccount.POST")) == _FOUR_PER_SECOND
    assert policy.override_for(parse_operation_key("shipping_v2.linkCarrierAccount.PUT")) == RatePlan(rate=10.0, burst=10)


@pytest.mark.os_agnostic
def test_a_policy_refuses_a_repeated_key_naming_it() -> None:
    key = parse_operation_key("orders_v0.getOrder")

    with pytest.raises(ValueError, match=r"^override key 'orders_v0.getOrder' appears twice; give each key one override$"):
        RatePolicy(enabled=True, share=1.0, overrides=((key, _FOUR_PER_SECOND), (key, _FOUR_PER_SECOND)))
