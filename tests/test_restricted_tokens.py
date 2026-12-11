"""Restricted Data Tokens against real local sockets: requested, used, kept and renewed.

The transport is built the way production builds it (:func:`create_transport`); one fake
server plays both the Tokens API and the restricted operations, another plays Login with
Amazon. Only the clock, the jitter and the rate limiter are handed in.
"""

from __future__ import annotations

import importlib
import json
import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import pytest
from sp_api_fakes import TEST_CLIENT_ID, FakeClock, FakeServer, Recorded, Reply, Silent, local_overrides, make_settings, running_server

from lib_amazon_api.adapters.rate_limiter import CallerIdentity, RateLimiter
from lib_amazon_api.adapters.restricted_tokens import RestrictedDataTokenProvider
from lib_amazon_api.apis.merchant_fulfillment_v0 import MerchantFulfillmentClient
from lib_amazon_api.apis.orders_2026_01_01 import Orders20260101Client
from lib_amazon_api.apis.orders_v0 import OrdersV0Client
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.apis.tokens_2021_03_01.models import RestrictedResourceMethod
from lib_amazon_api.application.operations import OperationSpec
from lib_amazon_api.composition import TransportOverrides, create_transport
from lib_amazon_api.config import AmazonSettings, ConfigurationError
from lib_amazon_api.domain import AccessToken, AuthenticationError, GrantlessScope, RateLimitSpec, RateSource, RequestTimeoutError
from lib_amazon_api.domain.restricted import RESTRICTED_OPERATIONS, OperationKey, RestrictedResource

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lib_amazon_api.adapters.sp_api_transport import SpApiTransport

TOKENS_PATH = "/tokens/2021-03-01/restrictedDataToken"
ORDER = {"payload": {"AmazonOrderId": "123-1234567-1234567"}}
LWA_TOKEN = "Atza|lwa-token"
# Orders v0 is deprecated in its model; every call of it warns, which these tests do not examine.
pytestmark = pytest.mark.filterwarnings("ignore:get.* is deprecated in the model:DeprecationWarning")


class SpApi:
    """Answers the Tokens API with numbered RDTs and every other path with a fixed answer."""

    def __init__(self, *, expires_in: int | None = 3600) -> None:
        self.expires_in = expires_in
        self.issued = 0
        self.refuse_next_restricted_call = False
        self.refuse_every_restricted_call = False
        self.refuse_token_requests = False
        self.token_failures = 0

    def __call__(self, request: Recorded) -> Reply:
        if request.path == TOKENS_PATH:
            if self.refuse_token_requests:
                return Reply(status=403, body=b'{"errors":[{"code":"Unauthorized","message":"Access to requested resource is denied."}]}')
            if self.token_failures:
                self.token_failures -= 1
                return Reply(status=503, body=b'{"errors":[{"code":"ServiceUnavailable","message":"try again"}]}')
            self.issued += 1
            answer: dict[str, Any] = {"restrictedDataToken": f"Atz.sprdt|rdt-{self.issued}"}
            if self.expires_in is not None:
                answer["expiresIn"] = self.expires_in
            return Reply(body=json.dumps(answer).encode())
        restricted = request.headers["x-amz-access-token"].startswith("Atz.sprdt|")
        if restricted and (self.refuse_next_restricted_call or self.refuse_every_restricted_call):
            self.refuse_next_restricted_call = False
            return Reply(status=403, body=b'{"errors":[{"code":"Unauthorized","message":"Access to requested resource is denied."}]}')
        return Reply(body=json.dumps(ORDER).encode())


@pytest.fixture
def lwa() -> Iterator[FakeServer]:
    answer = json.dumps({"access_token": LWA_TOKEN, "token_type": "bearer", "expires_in": 3600}).encode()
    with running_server(lambda _request: Reply(body=answer)) as server:
        yield server


@pytest.fixture
def sp_api() -> SpApi:
    return SpApi()


@pytest.fixture
def sp(sp_api: SpApi) -> Iterator[FakeServer]:
    with running_server(sp_api) as server:
        yield server


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def _transport(sp: FakeServer, lwa: FakeServer, clock: FakeClock, *, scope: GrantlessScope | None = None, **changes: Any) -> SpApiTransport:
    settings = make_settings(**({"seller_id": "SELLER1", "token_cache": {"enabled": False, "refresh_margin": 60.0}} | changes))
    return sp.owns(create_transport(settings, scope=scope, overrides=local_overrides(sp, lwa, clock, jitter=lambda: 0.0)))


def _token_requests(sp: FakeServer) -> list[Recorded]:
    return [request for request in sp.requests if request.path == TOKENS_PATH]


def _calls(sp: FakeServer) -> list[Recorded]:
    return [request for request in sp.requests if request.path != TOKENS_PATH]


@pytest.mark.os_agnostic
def test_an_orders_v0_call_goes_with_a_restricted_data_token(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    OrdersV0Client(_transport(sp, lwa, clock)).get_order(order_id="123-1234567-1234567")

    token_request, call = sp.requests
    assert token_request.path == TOKENS_PATH
    assert token_request.headers["x-amz-access-token"] == LWA_TOKEN
    assert json.loads(token_request.body) == {
        "restrictedResources": [{"method": "GET", "path": "/orders/v0/orders/{orderId}", "dataElements": ["buyerInfo", "shippingAddress"]}]
    }
    assert call.path == "/orders/v0/orders/123-1234567-1234567"
    assert call.headers["x-amz-access-token"] == "Atz.sprdt|rdt-1"


@pytest.mark.os_agnostic
def test_a_restricted_operation_without_data_elements_names_none(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    MerchantFulfillmentClient(_transport(sp, lwa, clock)).get_shipment(shipment_id="11111111-2222-4333-8444-555555555555")

    assert json.loads(_token_requests(sp)[0].body) == {"restrictedResources": [{"method": "GET", "path": "/mfn/v0/shipments/{shipmentId}"}]}
    assert _calls(sp)[0].headers["x-amz-access-token"] == "Atz.sprdt|rdt-1"


@pytest.mark.os_agnostic
def test_one_token_serves_every_order_until_it_nears_expiry(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    orders = OrdersV0Client(_transport(sp, lwa, clock))

    orders.get_order(order_id="111-1111111-1111111")
    orders.get_order(order_id="222-2222222-2222222")
    clock.advance(3600 - 60 - 1)
    orders.get_order(order_id="333-3333333-3333333")
    assert len(_token_requests(sp)) == 1

    clock.advance(1)
    orders.get_order(order_id="444-4444444-4444444")
    assert len(_token_requests(sp)) == 2
    assert [call.headers["x-amz-access-token"] for call in _calls(sp)] == ["Atz.sprdt|rdt-1"] * 3 + ["Atz.sprdt|rdt-2"]


@pytest.mark.os_agnostic
def test_each_operation_has_its_own_token(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    orders = OrdersV0Client(_transport(sp, lwa, clock))

    orders.get_order(order_id="111-1111111-1111111")
    orders.get_order_address(order_id="111-1111111-1111111")
    orders.get_order(order_id="222-2222222-2222222")

    paths = [json.loads(request.body)["restrictedResources"][0]["path"] for request in _token_requests(sp)]
    assert paths == ["/orders/v0/orders/{orderId}", "/orders/v0/orders/{orderId}/address"]


@pytest.mark.os_agnostic
def test_an_answer_without_expires_in_lives_the_documented_hour(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server(SpApi(expires_in=None)) as sp:
        orders = OrdersV0Client(_transport(sp, lwa, clock))
        orders.get_order(order_id="111-1111111-1111111")
        clock.advance(3600 - 60 - 1)
        orders.get_order(order_id="222-2222222-2222222")
        assert len(_token_requests(sp)) == 1
        clock.advance(1)
        orders.get_order(order_id="333-3333333-3333333")
        assert len(_token_requests(sp)) == 2


@pytest.mark.os_agnostic
def test_a_refused_token_is_requested_again_and_the_call_retried(sp_api: SpApi, sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    orders = OrdersV0Client(_transport(sp, lwa, clock))
    orders.get_order(order_id="111-1111111-1111111")
    sp_api.refuse_next_restricted_call = True

    orders.get_order(order_id="222-2222222-2222222")

    assert [call.headers["x-amz-access-token"] for call in _calls(sp)] == ["Atz.sprdt|rdt-1", "Atz.sprdt|rdt-1", "Atz.sprdt|rdt-2"]


@pytest.mark.os_agnostic
def test_a_restricted_call_refused_twice_raises_and_asks_no_more(sp_api: SpApi, sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    sp_api.refuse_every_restricted_call = True

    with pytest.raises(AuthenticationError, match="getOrder answered HTTP 403: the call was refused twice") as caught:
        OrdersV0Client(_transport(sp, lwa, clock)).get_order(order_id="111-1111111-1111111")

    assert [call.headers["x-amz-access-token"] for call in _calls(sp)] == ["Atz.sprdt|rdt-1", "Atz.sprdt|rdt-2"]
    assert len(_token_requests(sp)) == 2
    assert caught.value.operation == "getOrder"


@pytest.mark.os_agnostic
def test_a_restricted_data_token_request_gets_no_more_than_the_call_budget(lwa: FakeServer, clock: FakeClock) -> None:
    def silent_tokens_api(request: Recorded) -> Reply | Silent:
        return Silent() if request.path == TOKENS_PATH else Reply(body=json.dumps(ORDER).encode())

    # getOrder's bucket (0.5 per second, burst 30) is emptied first, so the call waits 2 seconds
    # of its 3 second budget before it asks for the token: the Tokens API call, which runs through
    # a transport of its own, gets the 1 second left, not its own 3 seconds or the 30 per exchange.
    limiter = RateLimiter(clock=clock)
    get_order = OperationSpec(
        api="orders_v0",
        operation_id="getOrder",
        method="GET",
        path="/orders/v0/orders/{orderId}",
        rate_limit=RateLimitSpec(rate=0.5, burst=30, source=RateSource.MODEL),
    )
    for _ in range(30):
        limiter.acquire(CallerIdentity(application=TEST_CLIENT_ID, partner="SELLER1", region="EU"), get_order)
    settings = make_settings(seller_id="SELLER1", http={"request_timeout": 30.0, "lwa_timeout": 30.0, "max_retries": 0, "call_timeout": 3.0})
    with running_server(silent_tokens_api) as sp:
        overrides = local_overrides(sp, lwa, clock, jitter=lambda: 0.0, limiter=limiter)
        orders = OrdersV0Client(sp.owns(create_transport(settings, overrides=overrides)))
        start = time.perf_counter()

        with pytest.raises(RequestTimeoutError, match="createRestrictedDataToken got no complete answer within 1 seconds"):
            orders.get_order(order_id="111-1111111-1111111")

        elapsed = time.perf_counter() - start
        assert 1.0 <= elapsed < 2.5
        assert _calls(sp) == []
    assert clock.sleeps == [2.0]


@pytest.mark.os_agnostic
def test_a_tokens_api_server_error_is_retried_before_the_call_is_sent(sp_api: SpApi, sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    sp_api.token_failures = 1

    OrdersV0Client(_transport(sp, lwa, clock, http={"request_timeout": 5.0, "lwa_timeout": 5.0, "max_retries": 1})).get_order(order_id="111-1111111-1111111")

    assert len(_token_requests(sp)) == 2
    assert [call.headers["x-amz-access-token"] for call in _calls(sp)] == ["Atz.sprdt|rdt-1"]
    assert clock.sleeps == [0.5]


@pytest.mark.os_agnostic
def test_a_refused_restricted_data_token_names_the_setting_that_goes_without_one(sp_api: SpApi, sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    sp_api.refuse_token_requests = True

    with pytest.raises(AuthenticationError) as caught:
        OrdersV0Client(_transport(sp, lwa, clock)).get_order(order_id="111-1111111-1111111")

    message = str(caught.value)
    assert message.startswith("createRestrictedDataToken refused a Restricted Data Token for GET /orders/v0/orders/{orderId} with buyerInfo")
    assert "[amazon.restricted_data] enabled = false" in message
    assert (caught.value.status, caught.value.operation) == (403, "createRestrictedDataToken")
    assert _calls(sp) == []


@pytest.mark.os_agnostic
def test_orders_2026_needs_no_token(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    Orders20260101Client(_transport(sp, lwa, clock)).get_order(order_id="123-1234567-1234567")

    assert _token_requests(sp) == []
    assert _calls(sp)[0].headers["x-amz-access-token"] == LWA_TOKEN


@pytest.mark.os_agnostic
def test_a_report_document_goes_with_the_access_token(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    ReportsClient(_transport(sp, lwa, clock)).get_report_document(report_document_id="DOC-1")

    assert _token_requests(sp) == []
    assert _calls(sp)[0].headers["x-amz-access-token"] == LWA_TOKEN


@pytest.mark.os_agnostic
def test_report_documents_switched_on_go_with_a_token_for_the_document_path(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    transport = _transport(sp, lwa, clock, restricted_data={"report_documents": True})

    ReportsClient(transport).get_report_document(report_document_id="DOC-1")

    assert [json.loads(request.body) for request in _token_requests(sp)] == [
        {"restrictedResources": [{"method": "GET", "path": "/reports/2021-06-30/documents/{reportDocumentId}"}]}
    ]
    assert _calls(sp)[0].headers["x-amz-access-token"] == "Atz.sprdt|rdt-1"


@pytest.mark.os_agnostic
def test_switched_off_every_call_goes_with_the_access_token(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    OrdersV0Client(_transport(sp, lwa, clock, restricted_data={"enabled": False})).get_order(order_id="123-1234567-1234567")

    assert _token_requests(sp) == []
    assert _calls(sp)[0].headers["x-amz-access-token"] == LWA_TOKEN


@pytest.mark.os_agnostic
def test_without_data_elements_only_the_three_orders_operations_go_without_a_token(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    transport = _transport(sp, lwa, clock, restricted_data={"data_elements": ""})

    OrdersV0Client(transport).get_order(order_id="123-1234567-1234567")
    OrdersV0Client(transport).get_order_address(order_id="123-1234567-1234567")

    assert [call.headers["x-amz-access-token"] for call in _calls(sp)] == [LWA_TOKEN, "Atz.sprdt|rdt-1"]


@pytest.mark.os_agnostic
def test_a_grantless_transport_never_requests_a_token(sp: FakeServer, lwa: FakeServer, clock: FakeClock) -> None:
    MerchantFulfillmentClient(_transport(sp, lwa, clock, scope=GrantlessScope.NOTIFICATIONS)).get_shipment(shipment_id="11111111-2222-4333-8444-555555555555")

    assert _token_requests(sp) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("expires_in", [100000000000000, 86401, 0, -5], ids=["overflowing", "over-a-day", "zero", "negative"])
def test_a_token_lifetime_outside_one_day_is_an_authentication_error(lwa: FakeServer, clock: FakeClock, expires_in: int) -> None:
    with running_server(SpApi(expires_in=expires_in)) as sp:
        with pytest.raises((AuthenticationError, OverflowError)) as refused:
            OrdersV0Client(_transport(sp, lwa, clock)).get_order(order_id="123-1234567-1234567")

        assert _calls(sp) == []
    assert (type(refused.value), str(refused.value)) == (
        AuthenticationError,
        f"createRestrictedDataToken answered with expiresIn {expires_in}, outside 1 to 86400 seconds",
    )


@pytest.mark.os_agnostic
def test_a_token_lifetime_of_one_day_is_kept(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server(SpApi(expires_in=86400)) as sp:
        orders = OrdersV0Client(_transport(sp, lwa, clock))
        orders.get_order(order_id="111-1111111-1111111")
        clock.advance(86400 - 61)
        orders.get_order(order_id="222-2222222-2222222")

        assert len(_token_requests(sp)) == 1


@pytest.mark.os_agnostic
def test_an_answer_without_a_token_is_an_authentication_error(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([Reply(body=b'{"expiresIn": 3600}')]) as sp:
        with pytest.raises(AuthenticationError, match="without a restrictedDataToken"):
            OrdersV0Client(_transport(sp, lwa, clock)).get_order(order_id="123-1234567-1234567")
        assert len(sp.requests) == 1


@pytest.mark.os_agnostic
def test_in_the_sandbox_the_token_comes_from_production_and_the_call_goes_to_the_sandbox(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server(SpApi()) as production, running_server(SpApi()) as sandbox:
        settings = make_settings(sandbox=True)
        overrides = local_overrides(sandbox, lwa, clock, production_endpoint=production.url, jitter=lambda: 0.0, limiter=RateLimiter(clock=clock, sandbox=True))

        OrdersV0Client(sandbox.owns(create_transport(settings, overrides=overrides))).get_order(order_id="TEST_CASE_200")

        sent_to_production = [(request.path, request.headers["x-amz-access-token"]) for request in production.requests]
        sent_to_sandbox = [(request.path, request.headers["x-amz-access-token"]) for request in sandbox.requests]
    assert sent_to_production == [(TOKENS_PATH, LWA_TOKEN)]
    assert sent_to_sandbox == [("/orders/v0/orders/TEST_CASE_200", "Atz.sprdt|rdt-1")]


@pytest.mark.os_agnostic
def test_a_production_endpoint_override_must_be_https_or_loopback(lwa: FakeServer, clock: FakeClock) -> None:
    settings = AmazonSettings.model_validate({"client_id": "app", "client_secret": "secret", "refresh_token": "refresh", "region": "EU", "sandbox": True})

    with pytest.raises(ConfigurationError, match=r"^production_endpoint must be an https URL"):
        create_transport(settings, overrides=TransportOverrides(production_endpoint="http://198.51.100.7/", lwa_url=lwa.url, clock=clock))


def _operation_specs(api: str) -> dict[str, OperationSpec]:
    module = importlib.import_module(f"lib_amazon_api.apis.{api}.client")
    return {value.operation_id: value for value in vars(module).values() if isinstance(value, OperationSpec)}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("key", sorted(RESTRICTED_OPERATIONS), ids=lambda key: f"{key.api}.{key.operation_id}")
def test_every_restricted_row_names_a_generated_operation_whose_method_the_tokens_api_takes(key: OperationKey) -> None:
    spec = _operation_specs(key.api)[key.operation_id]

    assert spec.method in {member.value for member in RestrictedResourceMethod}


@pytest.mark.os_agnostic
def test_the_restricted_operations_table_cannot_be_changed_at_run_time() -> None:
    table = cast("dict[OperationKey, object]", RESTRICTED_OPERATIONS)

    with pytest.raises(TypeError):
        table[OperationKey("orders_2026_01_01", "getOrder")] = RESTRICTED_OPERATIONS[OperationKey("orders_v0", "getOrder")]
    with pytest.raises(AttributeError):
        table.clear()


@pytest.mark.os_agnostic
def test_the_table_holds_every_operation_of_amazon_s_list_that_a_model_has() -> None:
    assert len(RESTRICTED_OPERATIONS) == 29
    assert {key.api for key in RESTRICTED_OPERATIONS} == {
        "easy_ship_2022_03_23",
        "merchant_fulfillment_v0",
        "orders_v0",
        "reports_2021_06_30",
        "shipment_invoicing_v0",
        "shipping_v1",
        "vendor_direct_fulfillment_orders_2021_12_28",
        "vendor_direct_fulfillment_orders_v1",
        "vendor_direct_fulfillment_shipping_2021_12_28",
        "vendor_direct_fulfillment_shipping_v1",
    }


class _BlockingIssuer:
    """Issues tokens at once, except for one path, whose request waits until it is released."""

    def __init__(self, *, blocked_path: str) -> None:
        self.blocked_path = blocked_path
        self.entered = threading.Event()
        self.release = threading.Event()

    def issue(self, resource: RestrictedResource) -> AccessToken:
        if resource.path == self.blocked_path:
            self.entered.set()
            self.release.wait(10)
        return AccessToken(value=f"Atz.sprdt|{resource.path}", expires_at=datetime(2026, 1, 1, 1, tzinfo=UTC))


@pytest.mark.os_agnostic
def test_a_token_request_for_one_operation_never_holds_up_another_operation(clock: FakeClock) -> None:
    specs = _operation_specs("orders_v0")
    issuer = _BlockingIssuer(blocked_path=specs["getOrder"].path)
    provider = RestrictedDataTokenProvider(issuer=issuer, clock=clock)
    slow = threading.Thread(target=provider.token_for, args=(specs["getOrder"],), daemon=True)
    slow.start()
    try:
        assert issuer.entered.wait(5)
        other: list[AccessToken | None] = []
        fast = threading.Thread(target=lambda: other.append(provider.token_for(specs["getOrderItems"])), daemon=True)
        fast.start()
        fast.join(2)

        assert not fast.is_alive(), "getOrderItems waited for getOrder's token request"
        assert other[0] is not None
    finally:
        issuer.release.set()
        slow.join(5)
