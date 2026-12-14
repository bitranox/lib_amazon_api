"""The exceptions a generated method raises are the ones docs/calling-an-api.md and its own docstring name.

Refused input never reaches the transport: a ``TypeError`` for an unknown or missing parameter and
for a request body that breaks a request model's rules, a ``ValueError`` for a value that cannot be
sent (pydantic's ``ValidationError`` when a request-only model is built, ``ParameterValueError``
for a path value or a naive datetime). Everything after that is an ``AmazonApiError``.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Any

import pytest
from generator_harness import RecordingTransport, answer
from pydantic import ValidationError

import lib_amazon_api.apis._runtime as runtime_module
import lib_amazon_api.domain as domain_package
from lib_amazon_api.apis.feeds_2021_06_30.models import CreateFeedSpecification
from lib_amazon_api.apis.fulfillment_outbound_2020_07_01 import FulfillmentOutbound20200701Client
from lib_amazon_api.apis.fulfillment_outbound_2020_07_01.models import Address, CreateFulfillmentOrderItem, CreateFulfillmentOrderRequest, ShippingSpeedCategory
from lib_amazon_api.apis.orders_2026_01_01 import Orders20260101Client
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.apis.sellers_v1 import SellersClient
from lib_amazon_api.domain import AmazonApiError, ParameterValueError
from lib_amazon_api.domain import errors as domain_errors
from lib_amazon_api.domain.errors import UnexpectedResponseError

if TYPE_CHECKING:
    from collections.abc import Callable

_UTC = dt.UTC


def _order(address: Address) -> CreateFulfillmentOrderRequest:
    return CreateFulfillmentOrderRequest(
        seller_fulfillment_order_id="O-1",
        displayable_order_id="O-1",
        displayable_order_date=dt.datetime(2026, 1, 1, tzinfo=_UTC),
        displayable_order_comment="Thank you",
        shipping_speed_category=ShippingSpeedCategory.STANDARD,
        destination_address=address,
        items=[CreateFulfillmentOrderItem(seller_sku="SKU-1", seller_fulfillment_order_item_id="1", quantity=1)],
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("params", "message"),
    [({"order_id": "1", "colour": "red"}, "unexpected keyword argument 'colour'"), ({}, "missing required keyword argument 'order_id'")],
    ids=["unknown", "missing"],
)
def test_an_unknown_or_missing_parameter_is_a_type_error_and_nothing_is_sent(params: dict[str, Any], message: str) -> None:
    transport = RecordingTransport([])

    with pytest.raises(TypeError, match=message):
        Orders20260101Client(transport).get_order(**params)

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_body_whose_shared_model_lacks_a_required_field_is_a_type_error_and_nothing_is_sent() -> None:
    transport = RecordingTransport([])

    with pytest.raises(TypeError, match=r"^Address\.address_line1 is required in a request body$"):
        FulfillmentOutbound20200701Client(transport).create_fulfillment_order(body=_order(Address(name="A", postal_code="1", country_code="DE")))

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_request_only_model_built_with_an_unknown_field_is_a_validation_error_a_value_error() -> None:
    with pytest.raises(ValidationError) as caught:
        CreateFeedSpecification.model_validate({"feedType": "X", "marketplaceIds": ["A"], "inputFeedDocumentId": "D", "colour": "red"})

    assert isinstance(caught.value, ValueError)


def _dot_dot_path(transport: RecordingTransport) -> object:
    return Orders20260101Client(transport).get_order(order_id="..")


def _naive_datetime(transport: RecordingTransport) -> object:
    return ReportsClient(transport).get_reports(created_since=dt.datetime(2026, 1, 1, tzinfo=_UTC).replace(tzinfo=None))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("call", [_dot_dot_path, _naive_datetime], ids=["path-dot-dot", "naive-datetime"])
def test_a_value_that_cannot_be_sent_is_a_parameter_value_error_a_value_error_and_no_amazon_api_error(
    call: Callable[[RecordingTransport], object],
) -> None:
    transport = RecordingTransport([])

    with pytest.raises(ParameterValueError) as caught:
        call(transport)

    assert isinstance(caught.value, ValueError)
    assert not isinstance(caught.value, AmazonApiError)
    assert transport.requests == []


@pytest.mark.os_agnostic
def test_an_answer_that_does_not_match_its_model_is_an_amazon_api_error() -> None:
    transport = RecordingTransport([answer(200, {"payload": "not a list"})])

    with pytest.raises(UnexpectedResponseError) as caught:
        SellersClient(transport).get_marketplace_participations()

    assert isinstance(caught.value, AmazonApiError)
    assert len(transport.requests) == 1


@pytest.mark.os_agnostic
def test_unexpected_response_error_is_public_in_domain_errors_and_still_importable_from_the_runtime() -> None:
    assert "UnexpectedResponseError" in domain_errors.__all__
    assert "UnexpectedResponseError" in domain_package.__all__
    assert "UnexpectedResponseError" in runtime_module.__all__
    assert runtime_module.UnexpectedResponseError is UnexpectedResponseError is domain_package.UnexpectedResponseError
    assert UnexpectedResponseError.__module__ == "lib_amazon_api.domain.errors"


def _raises_section(method: Callable[..., object]) -> str:
    doc = method.__doc__ or ""
    return doc.split("Raises:", 1)[1]


@pytest.mark.os_agnostic
def test_a_method_with_a_path_parameter_names_type_error_parameter_value_error_and_amazon_api_error() -> None:
    section = _raises_section(Orders20260101Client.get_order)

    assert "TypeError: An unknown or a missing required keyword argument." in section
    assert "lib_amazon_api.domain.errors.ParameterValueError:" in section
    assert "lib_amazon_api.domain.errors.AmazonApiError:" in section
    assert "request body" not in section


@pytest.mark.os_agnostic
def test_a_method_with_a_body_names_the_body_refusals() -> None:
    section = " ".join(_raises_section(FulfillmentOutbound20200701Client.create_fulfillment_order).split())

    assert "a request body in which a model answers carry too" in section
    # The body's models declare limits (displayableOrderComment at most 750 characters, for one), and
    # that is the only value the method refuses as a ParameterValueError: it has no path parameter.
    assert "ParameterValueError: A value that cannot be sent (a ValueError): a value outside a limit the model declares (a RequestLimitError)." in section


@pytest.mark.os_agnostic
def test_a_method_with_a_datetime_parameter_names_parameter_value_error() -> None:
    assert "ParameterValueError" in _raises_section(ReportsClient.get_reports)


@pytest.mark.os_agnostic
def test_a_method_without_parameters_names_only_amazon_api_error_and_type_error() -> None:
    section = _raises_section(SellersClient.get_marketplace_participations)

    assert "ParameterValueError" not in section
    assert "request body" not in section
    assert "lib_amazon_api.domain.errors.AmazonApiError:" in section


@pytest.mark.os_agnostic
def test_a_pages_method_names_what_its_calls_raise() -> None:
    section = _raises_section(ReportsClient.iter_get_reports_pages)

    assert "ParameterValueError" in section
    assert "TypeError" in section
    assert "lib_amazon_api.domain.errors.AmazonApiError:" in section
