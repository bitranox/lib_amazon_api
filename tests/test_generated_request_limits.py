"""Generated clients refuse a request outside the limits Amazon's model declares, and send nothing.

A query list longer than its ``maxItems``, a request-only body model and a shared one (a model
answers carry too) outside their limits, a list that repeats an item where the model says
``uniqueItems`` (a query list, a list of enum values, a list of objects) and a number that is no
multiple of its ``multipleOf``, and an attachment list of a messaging request outside the item count
its model writes as ``maxLength``/``minLength``: each call raises :class:`RequestLimitError` before
the transport sees it, while an answer outside the same limits decodes.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest
from generator_harness import RecordingTransport, answer

from lib_amazon_api.apis.aplus_content_2020_11_01 import AplusContentClient
from lib_amazon_api.apis.aplus_content_2020_11_01.models import (
    ContentDocument,
    ContentModule,
    ContentModuleType,
    Decorator,
    DecoratorType,
    ParagraphComponent,
    PostContentDocumentRequest,
    StandardTextModule,
    TextComponent,
)
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.apis.listings_items_2021_08_01 import ListingsItems20210801Client
from lib_amazon_api.apis.listings_items_2021_08_01.models import ListingsItemPatchRequest
from lib_amazon_api.apis.messaging_v1 import MessagingV1Client
from lib_amazon_api.apis.messaging_v1.models import (
    Attachment,
    CreateConfirmCustomizationDetailsRequest,
    CreateDigitalAccessKeyRequest,
    CreateLegalDisclosureRequest,
    CreateWarrantyRequest,
    InvoiceRequest,
)
from lib_amazon_api.apis.replenishment_2022_11_07 import ReplenishmentClient
from lib_amazon_api.apis.replenishment_2022_11_07.models import (
    AggregationFrequency,
    GetSellingPartnerMetricsRequest,
    Metric,
    ProgramType,
    TimeInterval,
    TimePeriodType,
)
from lib_amazon_api.apis.services_v1 import ServicesClient
from lib_amazon_api.apis.services_v1.models import FixedSlotCapacity, FixedSlotCapacityQuery
from lib_amazon_api.apis.transfers_2024_06_01 import TransfersClient
from lib_amazon_api.apis.transfers_2024_06_01.models import GetPaymentMethodsPaymentMethodTypes
from lib_amazon_api.domain.errors import RequestLimitError

if TYPE_CHECKING:
    from pydantic import BaseModel

MARKETPLACE = "A1PA6795UKMFR9"


def _patch_request(patches: list[object]) -> ListingsItemPatchRequest:
    return ListingsItemPatchRequest.model_validate({"productType": "PRODUCT", "patches": patches})


@pytest.mark.os_agnostic
def test_a_generated_request_only_body_outside_its_limits_sends_nothing() -> None:
    transport = RecordingTransport([])
    client = ListingsItems20210801Client(transport)

    with pytest.raises(
        RequestLimitError, match=r"^patchListingsItem: ListingsItemPatchRequest\.patches must hold at least 1 item \(minItems 1 in the model\)$"
    ):
        client.patch_listings_item(seller_id="A2EXAMPLE", sku="SKU-1", marketplace_ids=[MARKETPLACE], body=_patch_request([]))

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_generated_query_list_outside_its_item_count_sends_nothing() -> None:
    transport = RecordingTransport([])

    with pytest.raises(RequestLimitError, match=r"^searchCatalogItems: 'marketplaceIds' must hold at most 1 item \(maxItems 1 in the model\)$"):
        CatalogItems20220401Client(transport).search_catalog_items(marketplace_ids=[MARKETPLACE, "A13V1IB3VIYZZH"])

    assert transport.requests == []


def _document(name: str) -> ContentDocument:
    module = ContentModule(content_module_type=ContentModuleType.STANDARD_TEXT)
    return ContentDocument(name=name, content_type="EBC", locale="de-DE", content_module_list=[module])


@pytest.mark.os_agnostic
def test_a_generated_shared_body_model_is_held_to_its_limits_in_a_request_and_not_in_an_answer() -> None:
    long_name = "N" * 101
    transport = RecordingTransport([answer(200, {"warnings": [], "contentRecord": {"contentReferenceKey": "K", "contentMetadata": None}})])
    client = AplusContentClient(transport)

    with pytest.raises(
        RequestLimitError, match=r"^createContentDocument: ContentDocument\.name must be at most 100 characters long \(maxLength 100 in the model\)$"
    ):
        client.create_content_document(
            marketplace_id=MARKETPLACE, post_content_document_request=PostContentDocumentRequest(content_document=_document(long_name))
        )
    decoded = ContentDocument.model_validate({"name": long_name, "contentType": "EBC", "locale": "x", "contentModuleList": []})

    assert transport.requests == []
    assert (decoded.name, decoded.locale, decoded.content_module_list) == (long_name, "x", [])


def _metrics_request(metrics: list[Metric]) -> GetSellingPartnerMetricsRequest:
    return GetSellingPartnerMetricsRequest(
        aggregation_frequency=AggregationFrequency.MONTH,
        time_interval=TimeInterval(start_date=datetime(2026, 1, 1, tzinfo=UTC), end_date=datetime(2026, 2, 1, tzinfo=UTC)),
        metrics=metrics,
        time_period_type=TimePeriodType.PERFORMANCE,
        marketplace_id=MARKETPLACE,
        program_types=[ProgramType.SUBSCRIBE_AND_SAVE],
    )


@pytest.mark.os_agnostic
def test_a_generated_list_of_enum_values_that_repeats_one_sends_nothing_and_a_distinct_one_is_sent() -> None:
    transport = RecordingTransport([answer(200, {})])
    client = ReplenishmentClient(transport)
    repeated = [Metric.TOTAL_SUBSCRIPTIONS_REVENUE, Metric.ACTIVE_SUBSCRIPTIONS, Metric.TOTAL_SUBSCRIPTIONS_REVENUE]

    with pytest.raises(
        RequestLimitError,
        match=r"^getSellingPartnerMetrics: GetSellingPartnerMetricsRequest\.metrics\[2\] must differ from item \[0\] \(uniqueItems true in the model\)$",
    ):
        client.get_selling_partner_metrics(body=_metrics_request(repeated))
    assert transport.requests == []

    client.get_selling_partner_metrics(body=_metrics_request(repeated[:2]))
    assert len(transport.requests) == 1


@pytest.mark.os_agnostic
def test_a_generated_list_of_objects_that_repeats_one_sends_nothing() -> None:
    transport = RecordingTransport([])
    bold = Decorator(type_=DecoratorType.STYLE_BOLD, offset=0, length=4)
    text = TextComponent(value="Text", decorator_set=[bold, Decorator(type_=DecoratorType.STYLE_ITALIC, offset=0, length=4), bold.model_copy()])
    module = ContentModule(content_module_type=ContentModuleType.STANDARD_TEXT, standard_text=StandardTextModule(body=ParagraphComponent(text_list=[text])))
    document = ContentDocument(name="N", content_type="EBC", locale="de-DE", content_module_list=[module])

    with pytest.raises(RequestLimitError, match=r"^createContentDocument: TextComponent\.decorator_set\[2\] must differ from item \[0\]"):
        AplusContentClient(transport).create_content_document(
            marketplace_id=MARKETPLACE, post_content_document_request=PostContentDocumentRequest(content_document=document)
        )

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_generated_query_list_that_repeats_a_value_sends_nothing() -> None:
    transport = RecordingTransport([])
    card = GetPaymentMethodsPaymentMethodTypes.CARD

    with pytest.raises(
        RequestLimitError, match=r"^getPaymentMethods: 'paymentMethodTypes'\[1\] must differ from item \[0\] \(uniqueItems true in the model\)$"
    ):
        TransfersClient(transport).get_payment_methods(marketplace_id=MARKETPLACE, payment_method_types=[card, card])

    assert transport.requests == []


def _slot_query(duration: float) -> FixedSlotCapacityQuery:
    return FixedSlotCapacityQuery(slot_duration=duration, start_date_time=datetime(2026, 1, 1, tzinfo=UTC), end_date_time=datetime(2026, 1, 2, tzinfo=UTC))


@pytest.mark.os_agnostic
def test_a_generated_number_that_is_no_multiple_of_its_step_sends_nothing_and_an_answer_with_one_decodes() -> None:
    transport = RecordingTransport([answer(200, {"slotDuration": 7})])
    client = ServicesClient(transport)

    with pytest.raises(
        RequestLimitError, match=r"^getFixedSlotCapacity: FixedSlotCapacityQuery\.slot_duration must be a multiple of 5 \(multipleOf 5 in the model\)$"
    ):
        client.get_fixed_slot_capacity(resource_id="R1", marketplace_ids=[MARKETPLACE], body=_slot_query(12))
    assert transport.requests == []

    decoded = client.get_fixed_slot_capacity(resource_id="R1", marketplace_ids=[MARKETPLACE], body=_slot_query(15))

    assert len(transport.requests) == 1
    assert decoded == FixedSlotCapacity(slot_duration=7)


# Amazon's messaging model writes the attachment count of five requests as maxLength 5 (and
# minLength 1 on two); the client reads them as item counts. Each row: the client method, the
# request model and the operation id the refusal names.
_ATTACHMENT_REQUESTS = [
    ("send_invoice", InvoiceRequest, "sendInvoice"),
    ("confirm_customization_details", CreateConfirmCustomizationDetailsRequest, "confirmCustomizationDetails"),
    ("create_legal_disclosure", CreateLegalDisclosureRequest, "createLegalDisclosure"),
    ("create_warranty", CreateWarrantyRequest, "CreateWarranty"),
    ("create_digital_access_key", CreateDigitalAccessKeyRequest, "createDigitalAccessKey"),
]
# The two whose model also writes minLength 1: a given list must not be empty.
_NOT_EMPTY = frozenset({"send_invoice", "create_warranty"})
_ATTACHMENT_IDS = [row[0] for row in _ATTACHMENT_REQUESTS]


def _attachments(count: int) -> list[Attachment]:
    return [Attachment(upload_destination_id=f"D{index}", file_name=f"f{index}.pdf") for index in range(count)]


def _send(method: str, request: object, transport: RecordingTransport) -> None:
    getattr(MessagingV1Client(transport), method)(amazon_order_id="123-1234567-1234567", marketplace_ids=[MARKETPLACE], body=request)


def _sent_attachments(transport: RecordingTransport) -> list[object]:
    return [json.loads(request.body or b"").get("attachments") for request in transport.requests]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("method", "model", "operation"), _ATTACHMENT_REQUESTS, ids=_ATTACHMENT_IDS)
def test_five_attachments_are_sent_and_a_sixth_sends_nothing(method: str, model: type[BaseModel], operation: str) -> None:
    transport = RecordingTransport([answer(201, {})])
    name = model.__name__

    _send(method, model(attachments=_attachments(5)), transport)
    with pytest.raises(RequestLimitError, match=rf"^{operation}: {name}\.attachments must hold at most 5 items \(maxLength 5 in the model\)$"):
        _send(method, model(attachments=_attachments(6)), transport)

    assert [len(cast("list[object]", sent)) for sent in _sent_attachments(transport)] == [5]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("method", "model", "operation"), _ATTACHMENT_REQUESTS, ids=_ATTACHMENT_IDS)
def test_an_empty_attachment_list_is_refused_only_where_the_model_says_min_length_1(method: str, model: type[BaseModel], operation: str) -> None:
    transport = RecordingTransport([answer(201, {})])
    name = model.__name__

    if method in _NOT_EMPTY:
        with pytest.raises(RequestLimitError, match=rf"^{operation}: {name}\.attachments must hold at least 1 item \(minLength 1 in the model\)$"):
            _send(method, model(attachments=[]), transport)
        assert transport.requests == []
    else:
        _send(method, model(attachments=[]), transport)
        assert _sent_attachments(transport) == [[]]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("method", "model", "operation"), _ATTACHMENT_REQUESTS, ids=_ATTACHMENT_IDS)
def test_no_attachment_list_at_all_is_sent(method: str, model: type[BaseModel], operation: str) -> None:
    del operation
    transport = RecordingTransport([answer(201, {})])

    _send(method, model(attachments=None), transport)

    assert _sent_attachments(transport) == [None]
