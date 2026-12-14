"""The guards of the production tests, checked without a network: what reaches the transport, and
which environment turns the production tests on.

They carry the integration markers like their subject, so they run with ``make testintegration``,
also without any credentials.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from production_credentials import (
    PRODUCTION_CREDENTIALS_FILE_VARIABLE,
    PRODUCTION_REGION_VARIABLE,
    PRODUCTION_SELLER_ID_VARIABLE,
    ProductionAccount,
    ReadOnlyTransport,
    WriteRefusedError,
    field_names,
    find_production_account,
)

from lib_amazon_api.apis.listings_items_2021_08_01 import ListingsItems20210801Client
from lib_amazon_api.apis.listings_items_2021_08_01.models import (
    ListingsItemPatchRequest,
    ListingsItemPutRequest,
    PatchListingsItemMode,
    PatchOperation,
    PatchOperationOp,
    PutListingsItemMode,
)
from lib_amazon_api.apis.orders_v0.models import Address, OrdersList
from lib_amazon_api.apis.sellers_v1 import SellersClient
from lib_amazon_api.application.operations import OperationRequest, RawResponse
from lib_amazon_api.domain import Region

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = [pytest.mark.integration, pytest.mark.local_only, pytest.mark.os_agnostic]


class _Recorder:
    """Stands in for the library's transport: records each request and answers ``body``."""

    def __init__(self, body: bytes = b'{"payload": []}') -> None:
        self.sent: list[OperationRequest] = []
        self._body = body

    def call(self, request: OperationRequest) -> RawResponse:
        self.sent.append(request)
        return RawResponse(status=200, headers={"content-type": "application/json"}, body=self._body)


def test_a_get_operation_passes_the_guard() -> None:
    recorder = _Recorder()

    SellersClient(ReadOnlyTransport(recorder)).get_marketplace_participations()

    assert [request.spec.operation_id for request in recorder.sent] == ["getMarketplaceParticipations"]


SELLER, SKU, MARKETPLACES = "SELLER", "SKU-1", ["A1PA6795UKMFR9"]

#: One call of each Listings Items write, with the method the guard must name.
WRITES: dict[str, tuple[str, Callable[[ListingsItems20210801Client], object]]] = {
    "deleteListingsItem": ("DELETE", lambda c: c.delete_listings_item(seller_id=SELLER, sku=SKU, marketplace_ids=MARKETPLACES)),
    "patchListingsItem": (
        "PATCH",
        lambda c: c.patch_listings_item(
            seller_id=SELLER,
            sku=SKU,
            marketplace_ids=MARKETPLACES,
            body=ListingsItemPatchRequest(product_type="PRODUCT", patches=[PatchOperation(op=PatchOperationOp.DELETE, path="/attributes/item_name")]),
        ),
    ),
    "putListingsItem": (
        "PUT",
        lambda c: c.put_listings_item(
            seller_id=SELLER, sku=SKU, marketplace_ids=MARKETPLACES, body=ListingsItemPutRequest(product_type="PRODUCT", attributes={})
        ),
    ),
}


@pytest.mark.parametrize("operation", sorted(WRITES))
def test_a_write_operation_is_refused_before_it_reaches_the_transport(operation: str) -> None:
    method, send = WRITES[operation]
    recorder = _Recorder()

    with pytest.raises(WriteRefusedError) as refused:
        send(ListingsItems20210801Client(ReadOnlyTransport(recorder)))

    assert (refused.value.operation, refused.value.method) == (operation, method)
    assert recorder.sent == []


PATCH_BODY = ListingsItemPatchRequest(product_type="PRODUCT", patches=[PatchOperation(op=PatchOperationOp.DELETE, path="/attributes/item_name")])

#: The two writes Amazon can validate without saving, sent in that mode.
PREVIEWS: dict[str, Callable[[ListingsItems20210801Client], object]] = {
    "patchListingsItem": lambda c: c.patch_listings_item(
        seller_id=SELLER, sku=SKU, marketplace_ids=MARKETPLACES, body=PATCH_BODY, mode=PatchListingsItemMode.VALIDATION_PREVIEW
    ),
    "putListingsItem": lambda c: c.put_listings_item(
        seller_id=SELLER,
        sku=SKU,
        marketplace_ids=MARKETPLACES,
        body=ListingsItemPutRequest(product_type="PRODUCT", attributes={}),
        mode=PutListingsItemMode.VALIDATION_PREVIEW,
    ),
}


@pytest.mark.parametrize("operation", sorted(PREVIEWS))
def test_a_write_sent_as_a_validation_preview_passes_the_guard(operation: str) -> None:
    recorder = _Recorder(body=b'{"sku": "SKU-1", "status": "VALID", "submissionId": "1", "issues": []}')

    PREVIEWS[operation](ListingsItems20210801Client(ReadOnlyTransport(recorder)))

    assert [request.spec.operation_id for request in recorder.sent] == [operation]
    assert ("mode", "VALIDATION_PREVIEW") in recorder.sent[0].query


def test_the_library_s_own_variables_do_not_turn_the_production_tests_on() -> None:
    environ = {
        "LIB_AMAZON_API___AMAZON__CLIENT_ID": "id",
        "LIB_AMAZON_API___AMAZON__CLIENT_SECRET": "secret",
        "LIB_AMAZON_API___AMAZON__REFRESH_TOKEN": "token",
    }

    assert isinstance(find_production_account(environ), str)


def test_a_credentials_file_and_a_region_make_an_account(tmp_path: Path) -> None:
    credentials = tmp_path / "production.txt"
    credentials.write_text("client_id=id\nsecurity_key=secret\nauth_token=token\n", encoding="utf-8")

    found = find_production_account({PRODUCTION_CREDENTIALS_FILE_VARIABLE: str(credentials), PRODUCTION_REGION_VARIABLE: "eu"})

    assert isinstance(found, ProductionAccount)
    assert found.region is Region.EU
    assert (found.credentials.client_id, found.credentials.client_secret, found.credentials.refresh_token) == ("id", "secret", "token")
    assert found.seller_id is None


def test_a_seller_id_line_in_the_credentials_file_names_the_seller(tmp_path: Path) -> None:
    credentials = tmp_path / "production.txt"
    credentials.write_text("client_id=id\nsecurity_key=secret\nauth_token=token\nseller_id=A1SELLER\n", encoding="utf-8")
    environ = {PRODUCTION_CREDENTIALS_FILE_VARIABLE: str(credentials), PRODUCTION_REGION_VARIABLE: "EU"}

    from_file = find_production_account(environ)
    from_variable = find_production_account(environ | {PRODUCTION_SELLER_ID_VARIABLE: "A2OTHER"})

    assert isinstance(from_file, ProductionAccount)
    assert isinstance(from_variable, ProductionAccount)
    assert (from_file.seller_id, from_variable.seller_id) == ("A1SELLER", "A2OTHER")


def test_field_names_are_the_wire_names_without_the_values() -> None:
    assert field_names(Address.model_validate({"Name": "Jane Doe", "City": "Vienna"})) == {"Name", "City"}


def test_field_names_merge_the_items_of_a_list() -> None:
    orders = OrdersList.model_validate({"Orders": [{"AmazonOrderId": "1"}, {"OrderStatus": "Shipped"}]})

    assert field_names(orders) == {"Orders", "Orders.[].AmazonOrderId", "Orders.[].OrderStatus"}
