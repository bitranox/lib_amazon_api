"""The FBA Inventory dynamic sandbox end to end: it answers from what earlier requests did.

``createInventoryItem``, ``addInventory`` and ``deleteInventoryItem`` are sandbox-only operations
(``x-amzn-api-sandbox-only``); ``getInventorySummaries`` is dynamic in the sandbox. Each test
creates an item under a fresh SKU, so runs do not see each other's items. The sandbox refuses to
delete an item that holds stock ("availableQuantity and reservedQuantity should be 0"), so the
item of the stock test stays in the sandbox account; its SKU names the test run.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from lib_amazon_api.apis.fba_inventory_v1 import FbaInventoryClient
from lib_amazon_api.apis.fba_inventory_v1.models import (
    AddInventoryRequest,
    CreateInventoryItemRequest,
    GetInventorySummariesGranularityType,
    InventoryItem,
    InventorySummary,
)
from lib_amazon_api.domain import Region
from lib_amazon_api.domain.errors import ApiError

if TYPE_CHECKING:
    from collections.abc import Callable

    from lib_amazon_api.adapters.sp_api_transport import SpApiTransport
    from lib_amazon_api.domain import GrantlessScope

pytestmark = [pytest.mark.integration, pytest.mark.local_only, pytest.mark.os_agnostic]

GERMANY = "A1PA6795UKMFR9"


@pytest.fixture
def inventory(sandbox_transports: Callable[[Region, GrantlessScope | None], SpApiTransport]) -> FbaInventoryClient:
    return FbaInventoryClient(sandbox_transports(Region.EU, None))


def _new_item(inventory: FbaInventoryClient) -> str:
    sku = f"LIBAMZ-IT-{uuid.uuid4().hex[:12]}"
    body = CreateInventoryItemRequest(seller_sku=sku, marketplace_id=GERMANY, product_name="lib_amazon_api integration test item")
    inventory.create_inventory_item(create_inventory_item_request_body=body)
    return sku


def _summaries(inventory: FbaInventoryClient, sku: str) -> list[InventorySummary]:
    answer = inventory.get_inventory_summaries(
        details=True,
        granularity_type=GetInventorySummariesGranularityType.MARKETPLACE,
        granularity_id=GERMANY,
        marketplace_ids=[GERMANY],
        seller_skus=[sku],
    )
    assert answer.payload is not None
    return list(answer.payload.inventory_summaries or [])


def test_a_created_item_appears_empty_and_is_gone_after_deleting_it(inventory: FbaInventoryClient) -> None:
    sku = _new_item(inventory)

    created = _summaries(inventory, sku)
    inventory.delete_inventory_item(seller_sku=sku, marketplace_id=GERMANY)
    deleted = _summaries(inventory, sku)

    assert [(summary.seller_sku, summary.total_quantity) for summary in created] == [(sku, 0)]
    assert deleted == []


def test_added_stock_shows_in_the_summary_and_blocks_the_delete(inventory: FbaInventoryClient) -> None:
    sku = _new_item(inventory)

    inventory.add_inventory(
        x_amzn_idempotency_token=uuid.uuid4().hex,
        add_inventory_request_body=AddInventoryRequest(inventory_items=[InventoryItem(seller_sku=sku, marketplace_id=GERMANY, quantity=7)]),
    )
    summaries = _summaries(inventory, sku)

    assert len(summaries) == 1
    details = summaries[0].inventory_details
    assert details is not None
    assert (summaries[0].seller_sku, summaries[0].total_quantity, details.fulfillable_quantity) == (sku, 7, 7)
    with pytest.raises(ApiError) as refused:
        inventory.delete_inventory_item(seller_sku=sku, marketplace_id=GERMANY)
    assert refused.value.status == 400
    assert [error.code for error in refused.value.errors] == ["InvalidInput"]
