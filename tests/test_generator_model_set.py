"""The generator over the whole model set: coverage, pagination table, sandbox-only marks.

These tests read every model file under ``spec/models`` through the generator's own reading
(schema and operations, no formatting), so they stay fast; the drift test runs the full generator.
"""

from __future__ import annotations

import collections
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from generate import GENERATED_FILES, REMOVED_STUBS
from generate.operations import OperationsResult, convert_operations
from generate.schema import SchemaConverter

if TYPE_CHECKING:
    from generate.ir import OperationDecl

SPEC_MODELS = Path(__file__).resolve().parents[1] / "spec" / "models"
_HTTP_METHODS = frozenset({"get", "put", "post", "delete", "patch", "head", "options"})


@dataclass(frozen=True, slots=True)
class _Read:
    stem: str
    spec_operations: int
    result: OperationsResult


def _read_all() -> list[_Read]:
    found: list[_Read] = []
    for relative in GENERATED_FILES:
        path = SPEC_MODELS / relative
        document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        converter = SchemaConverter(document, where=path.name)
        converter.convert_definitions()
        spec_operations = sum(1 for item in document["paths"].values() for method in item if method in _HTTP_METHODS)
        found.append(_Read(path.stem, spec_operations, convert_operations(document, converter, file_name=path.name)))
    return found


@pytest.fixture(scope="module")
def model_set() -> list[_Read]:
    return _read_all()


@pytest.mark.os_agnostic
def test_the_generator_reads_every_model_file_and_names_every_removed_stub() -> None:
    on_disk = {path.relative_to(SPEC_MODELS).as_posix() for path in SPEC_MODELS.rglob("*.json")}
    stubs = {path.relative_to(SPEC_MODELS).as_posix() for path in SPEC_MODELS.rglob("*.md")}

    assert set(GENERATED_FILES) == on_disk
    assert len(GENERATED_FILES) == len(on_disk) == 73
    assert set(REMOVED_STUBS) == stubs
    assert len(REMOVED_STUBS) == 4


@pytest.mark.os_agnostic
def test_every_operation_of_every_file_becomes_one_method(model_set: list[_Read]) -> None:
    per_file = {read.stem: (read.spec_operations, len(read.result.operations)) for read in model_set}
    names = [(read.stem, operation.method_name) for read in model_set for operation in read.result.operations]

    assert {stem: counts for stem, counts in per_file.items() if counts[0] != counts[1]} == {}
    assert sum(spec for spec, _ in per_file.values()) == 394
    assert len(names) == len(set(names)) == 394


@pytest.mark.os_agnostic
def test_a_shared_operation_id_gets_one_method_per_http_method(model_set: list[_Read]) -> None:
    operations = next(read for read in model_set if read.stem == "shippingV2").result.operations

    linked = sorted((operation.method_name, operation.http_method) for operation in operations if operation.operation_id == "linkCarrierAccount")

    assert linked == [("link_carrier_account_post", "POST"), ("link_carrier_account_put", "PUT")]


def _ops(*entries: str) -> frozenset[str]:
    return frozenset(entries)


_FBA_INBOUND = "fulfillmentInbound_2024-03-20"
#: docs/systemdesign/sp-api-facts.md, section 8: (request parameter, response path) -> operations.
PAGINATION = {
    ("paginationToken", "pagination.nextToken"): _ops(
        "dataKiosk_2023-11-15:getQueries",
        "externalFulfillmentShipments_2024-09-11:getShipments",
        *(
            f"{_FBA_INBOUND}:{name}"
            for name in (
                "listInboundPlans",
                "listInboundPlanBoxes",
                "listInboundPlanItems",
                "listPackingGroupBoxes",
                "listPackingGroupItems",
                "listPackingOptions",
                "listInboundPlanPallets",
                "listPlacementOptions",
                "listShipmentBoxes",
                "listShipmentContentUpdatePreviews",
                "listDeliveryWindowOptions",
                "listShipmentItems",
                "listShipmentPallets",
                "getSelfShipAppointmentSlots",
                "listTransportationOptions",
            )
        ),
        "messaging_2026-04-20:listAutomationConfigurations",
        "orders_2026-01-01:searchOrders",
        "promotions_2025-12-01:searchPromotions",
    ),
    ("nextToken", "nextToken"): _ops(
        "awd_2024-05-09:listInboundShipments",
        "awd_2024-05-09:listInventory",
        "awd_2024-05-09:listOutbounds",
        "awd_2024-05-09:listReplenishmentOrders",
        "externalFulfillmentReturns_2024-09-11:listReturns",
        "feeds_2021-06-30:getFeeds",
        "financeRemittance-2026-03-17:getRemittanceHeaders",
        "financesInvoices_2026-06-25:getInvoiceHeaders",
        "finances_2024-06-19:listBalances",
        "finances_2024-06-19:listSummary",
        "transfers_2024-06-01:listPayouts",
        "transfers_2024-06-01:listExpectedPayouts",
        "InvoicesApiModel_2024-06-19:getInvoicesExports",
        "InvoicesApiModel_2024-06-19:getInvoices",
        "reports_2021-06-30:getReports",
        "support_2025-02-01:listContacts",
    ),
    ("NextToken", "payload.NextToken"): _ops(
        "financesV0:listFinancialEventGroups",
        "financesV0:listFinancialEventsByGroupId",
        "financesV0:listFinancialEventsByOrderId",
        "financesV0:listFinancialEvents",
        "fulfillmentInboundV0:getShipments",
        "fulfillmentInboundV0:getShipmentItems",
        "ordersV0:getOrders",
        "ordersV0:getOrderItems",
        "ordersV0:getOrderItemsBuyerInfo",
    ),
    ("nextToken", "payload.pagination.nextToken"): _ops(
        "vendorDirectFulfillmentOrdersV1:getOrders",
        "vendorDirectFulfillmentShippingV1:getShippingLabels",
        "vendorDirectFulfillmentShippingV1:getCustomerInvoices",
        "vendorDirectFulfillmentShippingV1:getPackingSlips",
        "vendorOrders:getPurchaseOrders",
        "vendorOrders:getPurchaseOrdersStatus",
        "vendorShipments:GetShipmentDetails",
        "vendorShipments:GetShipmentLabels",
    ),
    ("pageToken", "pagination.nextToken"): _ops(
        "actionItems_2026-06-01:listActionItems",
        "actionPlans_2026-06-01:listActionPlans",
        "catalogItems_2020-12-01:searchCatalogItems",
        "catalogItems_2022-04-01:searchCatalogItems",
        "fulfillmentOutbound_2026-07-04:listOrders",
        "listingsItems_2021-08-01:searchListingsItems",
        "vehicles_2024-11-01:getVehicles",
    ),
    ("nextToken", "pagination.nextToken"): _ops(
        "fbaInventory:getInventorySummaries",
        "vendorDirectFulfillmentOrders_2021-12-28:getOrders",
        "vendorDirectFulfillmentShipping_2021-12-28:getShippingLabels",
        "vendorDirectFulfillmentShipping_2021-12-28:getCustomerInvoices",
        "vendorDirectFulfillmentShipping_2021-12-28:getPackingSlips",
    ),
    ("nextPageToken", "nextPageToken"): _ops(
        "sellerWallet_2024-03-01:listAccountTransactions",
        "sellerWallet_2024-03-01:listTransferSchedules",
        "services:getRangeSlotCapacity",
        "services:getFixedSlotCapacity",
        "supplySources_2020-07-01:getSupplySources",
    ),
    ("nextToken", "payload.nextToken"): _ops(
        "finances_2024-06-19:listTransactions",
        "fulfillmentOutbound_2020-07-01:listAllFulfillmentOrders",
        "fulfillmentOutbound_2020-07-01:getFeatureInventory",
        "notifications:getSubscriptions",
    ),
    ("pageToken", "nextPageToken"): _ops(
        "aplusContent_2020-11-01:searchContentDocuments",
        "aplusContent_2020-11-01:listContentDocumentAsinRelations",
        "aplusContent_2020-11-01:searchContentPublishRecords",
    ),
    ("pageToken", "payload.nextPageToken"): _ops("services:getServiceJobs"),
    ("paginationToken", "selection.selectionDetails.pagination.nextToken"): _ops("promotions_2025-12-01:getSelection"),
    ("nextTokenForLineItems", "nextTokenForLineItems"): _ops("financeRemittance-2026-03-17:getRemittance", "financesInvoices_2026-06-25:getInvoice"),
}

#: Section 8 rows that get no pager, and why (the generator's pagination module says the same).
WITHOUT_PAGER = {
    # The token goes back in the POST body, not a parameter a pager could set.
    "support_2025-02-01:listCases": "nextToken",
    # The token is for createQuery's body.
    "dataKiosk_2023-11-15:getQuery": "pagination.nextToken",
    # The token is for getShipmentItems with QueryType=NEXT_TOKEN.
    "fulfillmentInboundV0:getShipmentItemsByShipmentId": "payload.NextToken",
    # The token is for getSelection's paginationToken; the answer holds it in four places.
    "promotions_2025-12-01:getPromotion": "selection.selectionDetails.pagination.nextToken",
}


def _pairs(model_set: list[_Read]) -> dict[tuple[str, str], set[str]]:
    found: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    for read in model_set:
        for operation in read.result.operations:
            if operation.pagination is not None:
                found[_pair(operation)].add(f"{read.stem}:{operation.operation_id}")
    return dict(found)


def _pair(operation: OperationDecl) -> tuple[str, str]:
    assert operation.pagination is not None
    wire = next(param.wire_name for param in operation.params if param.py_name == operation.pagination.request_param)
    return wire, ".".join(operation.pagination.token_wire_path)


@pytest.mark.os_agnostic
def test_every_paging_operation_gets_the_pair_of_the_facts_table(model_set: list[_Read]) -> None:
    assert _pairs(model_set) == {key: set(operations) for key, operations in PAGINATION.items()}
    assert sum(len(operations) for operations in PAGINATION.values()) == 81


@pytest.mark.os_agnostic
def test_only_the_listed_operations_have_a_token_in_the_answer_and_no_pager(model_set: list[_Read]) -> None:
    halves = {f"{read.stem}:{note.split(':', 1)[0]}": note for read in model_set for note in read.result.half_pagination}

    assert set(halves) == set(WITHOUT_PAGER)
    assert all(f"next-page token {path} but no token parameter" in halves[name] for name, path in WITHOUT_PAGER.items())


@pytest.mark.os_agnostic
def test_the_path_item_sandbox_mark_reaches_its_operations(model_set: list[_Read]) -> None:
    marked = {f"{read.stem}:{operation.operation_id}" for read in model_set for operation in read.result.operations if operation.sandbox_only}

    assert "fulfillmentOutbound_2020-07-01:submitFulfillmentOrderStatusUpdate" in marked
    assert "fbaInventory:createInventoryItem" in marked
    assert "externalFulfillmentShipments_2024-09-11:createSandboxShipment" in marked
    assert not any(name.startswith("catalogItems") for name in marked)
