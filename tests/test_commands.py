"""The functions behind the command line, called directly over a recording transport."""

from __future__ import annotations

import pytest
from generator_harness import RecordingTransport, answer

from lib_amazon_api.apis.catalog_items_2022_04_01.models import SearchCatalogItemsIdentifiersType
from lib_amazon_api.commands import CommandError, catalog_search


@pytest.mark.os_agnostic
@pytest.mark.parametrize("seller_id", [None, ""])
def test_a_sku_catalog_search_without_a_seller_id_is_refused_before_anything_is_sent(seller_id: str | None) -> None:
    # The CLI checks [amazon] seller_id before it gets here; a library caller does not, and the call
    # would reach Amazon with an empty sellerId and come back as an opaque 400.
    transport = RecordingTransport(answers=[answer(200, {"numberOfResults": 0, "items": []})])

    with pytest.raises(CommandError, match=r"^a SKU search needs the seller id: set \[amazon\] seller_id$"):
        catalog_search(
            transport, identifier="SKU-1", identifier_type=SearchCatalogItemsIdentifiersType.SKU, marketplace_ids=["A1PA6795UKMFR9"], seller_id=seller_id
        )

    assert transport.requests == []
