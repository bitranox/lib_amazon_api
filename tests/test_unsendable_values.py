"""Values that cannot travel as given are refused before anything is sent, and refused when read.

JSON has no NaN or infinity: pydantic-core would write such a float as ``null`` (which Amazon reads
as "absent" or "clear the value"), and a query parameter would carry the text ``nan``. An HTTP
header value is printable ASCII: a line break or control character would be reported as a
connection failure (and retried), a non-ASCII letter as a bare ``UnicodeEncodeError``.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta, timezone
from http import HTTPMethod
from typing import TYPE_CHECKING

import pytest
from sp_api_fakes import FakeClock, FakeServer, Reply, local_overrides, make_settings, running_server

from lib_amazon_api.apis._runtime import RequestBuilder, RequestModel, ResponseModel, decode_model, encode_scalar
from lib_amazon_api.apis.fba_inventory_v1 import FbaInventoryClient
from lib_amazon_api.apis.fba_inventory_v1.models import AddInventoryRequest
from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.product_fees_v0.models import MoneyType
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.apis.reports_2021_06_30.models import CreateReportSpecification
from lib_amazon_api.apis.supply_sources_2020_07_01 import SupplySourcesClient
from lib_amazon_api.application.operations import OperationSpec, RawResponse
from lib_amazon_api.composition import TransportOverrides, create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.documents import FeedDocuments
from lib_amazon_api.domain import DocumentError, ParameterValueError, UnexpectedResponseError
from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource
from lib_amazon_api.schemas import iter_rows, parse_document, parse_notification
from lib_amazon_api.schemas.reports.vendor_sales_report import VendorSalesReport

if TYPE_CHECKING:
    from collections.abc import Iterator

_NON_FINITE = [float("nan"), float("inf"), float("-inf")]
_NON_FINITE_IDS = ["nan", "inf", "minus-inf"]
_SPEC = OperationSpec(
    api="test_api", operation_id="putThing", method=HTTPMethod.PUT, path="/things", rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL)
)
_TOKEN = Reply(body=b'{"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}')


class _Loose(RequestModel):
    attributes: dict[str, object] | None = None


class _Priced(ResponseModel):
    amount: float | None = None


class _Stamped(ResponseModel):
    """A model answers and requests share, holding a date-time."""

    at: datetime | None = None


def _builder() -> RequestBuilder:
    return RequestBuilder(_SPEC)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("number", _NON_FINITE, ids=_NON_FINITE_IDS)
def test_a_model_float_field_refuses_nan_and_infinity(number: float) -> None:
    with pytest.raises(ValueError, match="finite number"):
        MoneyType(amount=number, currency_code="EUR")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("number", _NON_FINITE, ids=_NON_FINITE_IDS)
def test_a_body_holding_nan_or_infinity_in_a_free_form_map_is_refused_and_named(number: float) -> None:
    with pytest.raises(ParameterValueError) as refused:
        _builder().json_body(_Loose(attributes={"price": [{"value": number}]}))

    assert str(refused.value) == (
        "putThing: _Loose.attributes['price'][0]['value'] must be a finite number, not NaN or infinite (JSON has no such number; it would be sent as null)"
    )


@pytest.mark.os_agnostic
def test_a_model_built_without_validation_still_cannot_send_nan() -> None:
    sneaked = MoneyType.model_construct(amount=math.nan, currency_code="EUR")

    with pytest.raises(ParameterValueError, match=r"MoneyType\.amount must be a finite number"):
        _builder().json_body(sneaked)


@pytest.mark.os_agnostic
def test_a_finite_body_is_sent_as_json() -> None:
    builder = _builder()
    builder.json_body(MoneyType(amount=12.5, currency_code="EUR"))

    assert json.loads(builder.build().body or b"") == {"CurrencyCode": "EUR", "Amount": 12.5}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("number", _NON_FINITE, ids=_NON_FINITE_IDS)
def test_a_query_parameter_refuses_nan_and_infinity(number: float) -> None:
    with pytest.raises(ParameterValueError, match="a number parameter must be finite"):
        encode_scalar(number)


@pytest.mark.os_agnostic
def test_a_nan_query_parameter_sends_nothing() -> None:
    with running_server(lambda _request: _TOKEN) as sp:
        transport = sp.owns(create_transport(make_settings(), overrides=local_overrides(sp, sp, FakeClock())))
        with pytest.raises(ParameterValueError, match="finite"):
            SupplySourcesClient(transport).get_supply_sources(page_size=math.nan)
        assert sp.requests == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_an_answer_with_a_non_json_number_in_a_float_field_is_refused(literal: str) -> None:
    with pytest.raises(UnexpectedResponseError, match="finite number"):
        decode_model(_Priced, response=RawResponse(status=200, headers={}, body=f'{{"amount": {literal}}}'.encode()), operation="getPrice")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_a_report_document_with_a_non_json_number_is_refused(literal: str) -> None:
    content = f'{{"salesByAsin": [{{"asin": "B0", "orderedRevenue": {{"amount": {literal}, "currencyCode": "EUR"}}}}]}}'.encode()

    with pytest.raises(DocumentError):
        parse_document([content], model=VendorSalesReport)
    with pytest.raises(DocumentError):
        list(iter_rows([content], model=VendorSalesReport))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("literal", ["NaN", "Infinity"])
def test_a_notification_with_a_non_json_number_is_refused(literal: str) -> None:
    body = f'{{"NotificationType": "ANY_OFFER_CHANGED", "Payload": {{"price": {literal}}}}}'

    with pytest.raises(DocumentError, match="not valid JSON"):
        parse_notification(body)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", ["key\r\nx-injected: 1", "a\x00b", "a\tb", "M" + chr(0xFC) + "ller"], ids=["crlf", "nul", "tab", "non-ascii"])
def test_a_header_value_that_is_not_printable_ascii_is_refused_without_echoing_it(value: str) -> None:
    with pytest.raises(ParameterValueError) as refused:
        _builder().header("x-amzn-idempotency-token", value=value)

    assert str(refused.value) == "putThing: header 'x-amzn-idempotency-token' must be printable ASCII, without line breaks or control characters"


@pytest.mark.os_agnostic
def test_a_printable_header_value_is_kept() -> None:
    builder = _builder()
    builder.header("Accept-Language", value="de-DE")

    assert builder.build().headers == {"Accept-Language": "de-DE"}


@pytest.mark.os_agnostic
def test_a_header_value_with_a_line_break_sends_nothing_and_is_not_retried() -> None:
    with running_server(lambda _request: _TOKEN) as sp:
        transport = sp.owns(create_transport(make_settings(http={"max_retries": 4}), overrides=local_overrides(sp, sp, FakeClock())))
        with pytest.raises(ParameterValueError, match="printable ASCII"):
            FbaInventoryClient(transport).add_inventory(x_amzn_idempotency_token="t\r\nx: 1", add_inventory_request_body=AddInventoryRequest())
        assert sp.requests == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("content_type", ["text/plain\r\nx-injected: 1", "text/plain; charset=" + chr(0xE4)], ids=["crlf", "non-ascii"])
def test_a_feed_content_type_that_is_not_printable_ascii_is_refused_before_anything_is_sent(content_type: str, sp_server: FakeServer) -> None:
    transport = sp_server.owns(create_transport(make_settings(), overrides=local_overrides(sp_server, sp_server, FakeClock())))
    transfer = sp_server.owns(create_document_transfer(make_settings(), overrides=TransportOverrides(endpoint=sp_server.url)))
    feeds = FeedDocuments(feeds=FeedsClient(transport), transfer=transfer, policy=create_document_policy(make_settings()))

    with pytest.raises(ParameterValueError, match="content_type must be printable ASCII"):
        feeds.upload(b"sku\tprice\n", content_type=content_type)
    assert sp_server.requests == []


@pytest.fixture
def sp_server() -> Iterator[FakeServer]:
    with running_server(lambda _request: _TOKEN) as server:
        yield server


# Built from an aware value: the naive one is the case under test.
_NAIVE = datetime(2026, 1, 1, tzinfo=UTC).replace(tzinfo=None)


def _report(start: datetime) -> CreateReportSpecification:
    return CreateReportSpecification(report_type="GET_MERCHANT_LISTINGS_ALL_DATA", marketplace_ids=["A1PA6795UKMFR9"], data_start_time=start)


@pytest.mark.os_agnostic
def test_a_naive_datetime_in_a_request_body_is_refused_like_a_parameter_and_nothing_is_sent(sp_server: FakeServer) -> None:
    transport = sp_server.owns(create_transport(make_settings(), overrides=local_overrides(sp_server, sp_server, FakeClock())))

    with pytest.raises(ParameterValueError) as refused:
        ReportsClient(transport).create_report(body=_report(_NAIVE))

    assert str(refused.value) == "createReport: CreateReportSpecification.data_start_time needs a timezone (use an aware datetime, for example in UTC)"
    assert [request.path for request in sp_server.requests if request.path != "/auth/o2/token"] == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", [[_Stamped(at=_NAIVE)], {"window": {"from": _NAIVE}}], ids=["shared-model", "free-form"])
def test_a_naive_datetime_anywhere_in_a_body_is_refused(value: object) -> None:
    with pytest.raises(ParameterValueError, match="needs a timezone"):
        _builder().json_body(value)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("zone", [UTC, timezone(timedelta(hours=2))], ids=["utc", "plus-two"])
def test_an_aware_datetime_in_a_body_is_sent_with_its_offset(zone: timezone) -> None:
    builder = _builder()
    builder.json_body(_report(datetime(2026, 1, 1, tzinfo=zone)))

    sent = json.loads(builder.build().body or b"")["dataStartTime"]
    assert datetime.fromisoformat(sent.replace("Z", "+00:00")) == datetime(2026, 1, 1, tzinfo=zone)
