"""Generated clients refuse a request outside the limits Amazon's model declares, and send nothing.

A query list longer than its ``maxItems``, a request-only body model and a shared one (a model
answers carry too) outside their limits: each call raises :class:`RequestLimitError` before the
transport sees it, while an answer outside the same limits decodes.
"""

from __future__ import annotations

import pytest
from generator_harness import RecordingTransport, answer

from lib_amazon_api.apis.aplus_content_2020_11_01 import AplusContentClient
from lib_amazon_api.apis.aplus_content_2020_11_01.models import ContentDocument, ContentModule, ContentModuleType, PostContentDocumentRequest
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.apis.listings_items_2021_08_01 import ListingsItems20210801Client
from lib_amazon_api.apis.listings_items_2021_08_01.models import ListingsItemPatchRequest
from lib_amazon_api.domain.errors import RequestLimitError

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
