"""Read-only calls against a seller's live production account.

They run only when :mod:`production_credentials` finds an account (two environment variables) and
skip otherwise, like every integration test without its credentials. Each client sends through a
:class:`production_credentials.ReadOnlyTransport`, so an operation that is not a GET is refused
before it leaves the process, unless it is a Listings Items submission in Amazon's validation-only
mode (``mode=VALIDATION_PREVIEW``), which Amazon checks and does not save. Those tests also need
the seller id (a third variable) and skip without it; the stock they submit is 0.

The account's data changes between runs, so no test expects a value: each asserts the names of the
fields an answer carries, how the library behaves, or what the storage service answers. A test
whose data the account does not hold at the moment (no order in the last 30 days, no finished
settlement report) skips and says so.

Without the seller id a full run sends ten SP-API calls (getReportDocument three times, getOrders
and getOrderAddress twice, the rest once), three Tokens API requests, three Login with Amazon
requests (the token cache is off, so each transport asks once) and two downloads. With it, the
Listings Items tests add one searchListingsItems per Amazon store until one holds a listing the
seller fulfils, one validation preview each of patchListingsItem and putListingsItem, and two
getListingsItem. The module-scoped fixtures ask once and share the answer, and the process-wide
rate limiter spaces the calls by each operation's limits from the models.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx2
import pytest
from production_credentials import (
    ProductionAccount,
    ReadOnlyTransport,
    field_names,
    find_production_account,
    production_section,
)

from lib_amazon_api.apis.listings_items_2021_08_01 import ListingsItems20210801Client
from lib_amazon_api.apis.listings_items_2021_08_01.models import (
    GetListingsItemIncludedData,
    ListingsItemPatchRequest,
    ListingsItemPutRequest,
    ListingsItemPutRequestRequirements,
    ListingsItemSubmissionResponseStatus,
    PatchListingsItemMode,
    PatchOperation,
    PatchOperationOp,
    PutListingsItemMode,
    SearchListingsItemsIncludedData,
)
from lib_amazon_api.apis.orders_2026_01_01 import Orders20260101Client
from lib_amazon_api.apis.orders_2026_01_01.models import SearchOrdersIncludedData
from lib_amazon_api.apis.orders_v0 import OrdersV0Client
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.apis.reports_2021_06_30.models import GetReportsProcessingStatuses
from lib_amazon_api.apis.sellers_v1 import SellersClient
from lib_amazon_api.composition import create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.config import settings_from_section
from lib_amazon_api.documents import ReportDocuments
from lib_amazon_api.domain import resolve_marketplace
from lib_amazon_api.domain.errors import ApiError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pydantic import JsonValue

    from lib_amazon_api.apis.listings_items_2021_08_01.models import ListingsItemSubmissionResponse
    from lib_amazon_api.apis.orders_v0.models import Order

pytestmark = [
    pytest.mark.integration,
    pytest.mark.local_only,
    pytest.mark.os_agnostic,
    # Orders v0 is deprecated in the model, and its Restricted Data Token path is what these tests
    # call it for, so the library's DeprecationWarning is expected here.
    pytest.mark.filterwarnings("ignore:get.* is deprecated in the model:DeprecationWarning"),
]

#: How far back the tests look for orders and reports.
LOOKBACK = timedelta(days=30)
#: A report type every seller receives and that holds no personal data.
SETTLEMENT_REPORT = "GET_V2_SETTLEMENT_REPORT_DATA_FLAT_FILE"
#: Restricted Data Tokens off: every call carries the access token.
PLAIN: dict[str, object] = {"enabled": False}
#: Restricted Data Tokens on, with no data elements, and for report documents too.
RESTRICTED: dict[str, object] = {"enabled": True, "data_elements": [], "report_documents": True}
#: Restricted Data Tokens on with the default data elements (buyerInfo, shippingAddress).
DEFAULT_ELEMENTS: dict[str, object] = {"enabled": True}
#: Amazon's words when the application's roles do not cover the data elements asked for.
NO_ACCESS = "does not have access to one or more requested data elements"


@pytest.fixture(scope="module")
def account() -> ProductionAccount:
    found = find_production_account()
    if isinstance(found, str):
        pytest.skip(found)
    return found


def _transport(account: ProductionAccount, restricted_data: dict[str, object]) -> Iterator[ReadOnlyTransport]:
    with create_transport(settings_from_section(production_section(account, restricted_data=restricted_data))) as opened:
        yield ReadOnlyTransport(opened)


@pytest.fixture(scope="module")
def plain(account: ProductionAccount) -> Iterator[ReadOnlyTransport]:
    yield from _transport(account, PLAIN)


@pytest.fixture(scope="module")
def restricted(account: ProductionAccount) -> Iterator[ReadOnlyTransport]:
    yield from _transport(account, RESTRICTED)


@pytest.fixture(scope="module")
def default_elements(account: ProductionAccount) -> Iterator[ReadOnlyTransport]:
    yield from _transport(account, DEFAULT_ELEMENTS)


@dataclass(frozen=True, slots=True)
class Participation:
    """What the tests use of a marketplace the seller participates in."""

    domain: str
    currency: str


@pytest.fixture(scope="module")
def participations(plain: ReadOnlyTransport) -> dict[str, Participation]:
    """The marketplaces the seller participates in, by id (one getMarketplaceParticipations)."""
    answer = SellersClient(plain).get_marketplace_participations()
    return {
        entry.marketplace.id_: Participation(domain=entry.marketplace.domain_name or "", currency=entry.marketplace.default_currency_code or "")
        for entry in answer.payload or []
        if entry.marketplace is not None and entry.marketplace.id_ is not None and entry.participation is not None and entry.participation.is_participating
    }


def _stores(participations: dict[str, Participation]) -> list[str]:
    # A seller also participates in "Non-Amazon" marketplaces (measured: domains such as
    # si-prod-marketplace-de.stores.amazon.de), ids of their own for sales outside Amazon, which
    # hold no listings. The stores are the ones served at www.amazon.<tld>.
    return sorted(marketplace_id for marketplace_id, seen in participations.items() if seen.domain.startswith("www.amazon."))


@pytest.fixture(scope="module")
def marketplace_ids(participations: dict[str, Participation]) -> list[str]:
    """The ids of every marketplace the seller participates in, the Non-Amazon ones included."""
    return sorted(participations)


def _since() -> str:
    return (datetime.now(UTC) - LOOKBACK).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture(scope="module")
def recent_orders(plain: ReadOnlyTransport, marketplace_ids: list[str]) -> list[Order]:
    """Up to five orders of the last 30 days (one getOrders); skips when there is none."""
    answer = OrdersV0Client(plain).get_orders(marketplace_ids=marketplace_ids[:50], created_after=_since(), max_results_per_page=5)
    orders = (answer.payload.orders if answer.payload is not None else None) or []
    if not orders:
        pytest.skip(f"the account holds no order of the last {LOOKBACK.days} days")
    return orders


@pytest.fixture(scope="module")
def settlement_document_id(plain: ReadOnlyTransport) -> str:
    """The document id of a finished settlement report (one getReports); skips when there is none."""
    answer = ReportsClient(plain).get_reports(report_types=[SETTLEMENT_REPORT], processing_statuses=[GetReportsProcessingStatuses.DONE], page_size=10)
    for report in answer.reports or []:
        if report.report_document_id:
            return report.report_document_id
    pytest.skip("the account holds no finished settlement report")


def test_every_marketplace_the_seller_participates_in_is_in_the_library_s_table_for_its_region(
    account: ProductionAccount, participations: dict[str, Participation]
) -> None:
    assert _stores(participations), "the seller participates in no Amazon store"
    # The Non-Amazon marketplaces included: the table holds them under a -NONAMAZON code.
    regions = {marketplace_id: resolve_marketplace(marketplace_id).region for marketplace_id in participations}
    assert set(regions.values()) == {account.region}, regions


def test_get_orders_answers_each_order_with_its_id_status_and_purchase_date(recent_orders: list[Order]) -> None:
    for order in recent_orders:
        assert {"AmazonOrderId", "OrderStatus", "PurchaseDate"} <= field_names(order)


def test_an_order_address_with_a_restricted_data_token_holds_at_least_the_fields_of_one_without(
    plain: ReadOnlyTransport, restricted: ReadOnlyTransport, recent_orders: list[Order]
) -> None:
    order_id = recent_orders[0].amazon_order_id
    assert order_id is not None

    without = OrdersV0Client(plain).get_order_address(order_id=order_id)
    with_token = OrdersV0Client(restricted).get_order_address(order_id=order_id)

    # Without the role for personal data both answers hold the same fields; with it, the token's
    # answer adds the name and the street. Either way it never holds fewer.
    assert field_names(without) <= field_names(with_token)


def test_orders_asked_with_the_default_data_elements_are_answered_or_refused_with_a_400(
    default_elements: ReadOnlyTransport, marketplace_ids: list[str]
) -> None:
    # The Tokens API answers 400, not 401 or 403, when the application's roles do not cover the
    # data elements; with the role the token is issued and getOrders answers.
    try:
        OrdersV0Client(default_elements).get_orders(marketplace_ids=marketplace_ids[:50], created_after=_since(), max_results_per_page=1)
    except ApiError as refused:
        assert refused.status == 400
        assert NO_ACCESS in str(refused)


def test_search_orders_answers_each_order_with_its_id(plain: ReadOnlyTransport) -> None:
    answer = Orders20260101Client(plain).search_orders(
        created_after=datetime.now(UTC) - LOOKBACK,
        max_results_per_page=5,
        included_data=[SearchOrdersIncludedData.BUYER, SearchOrdersIncludedData.RECIPIENT],
    )
    orders = answer.orders or []
    if not orders:
        pytest.skip(f"the account holds no order of the last {LOOKBACK.days} days")
    for order in orders:
        assert "orderId" in field_names(order)


def test_a_report_document_the_tokens_api_refuses_a_token_for_is_fetched_with_the_access_token(
    restricted: ReadOnlyTransport, settlement_document_id: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="lib_amazon_api.adapters.restricted_tokens")

    document = ReportsClient(restricted).get_report_document(report_document_id=settlement_document_id)

    assert document.url
    warnings = [record for record in caplog.records if "Invalid or unsupported document ID found" in record.getMessage()]
    assert len(warnings) == 1


def test_a_settlement_report_downloads_and_its_content_type_names_utf_8(
    account: ProductionAccount, plain: ReadOnlyTransport, settlement_document_id: str
) -> None:
    settings = settings_from_section(production_section(account, restricted_data=PLAIN))
    with create_document_transfer(settings) as transfer:
        documents = ReportDocuments(reports=ReportsClient(plain), transfer=transfer, policy=create_document_policy(settings))
        with documents.download(settlement_document_id) as content:
            first = next(iter(content), b"")
            content_type = content.content_type

    assert first
    assert content_type is not None
    assert content_type.lower().replace(" ", "") == "text/plain;charset=utf-8"


def test_the_storage_service_answers_a_range_request_with_206(plain: ReadOnlyTransport, settlement_document_id: str) -> None:
    url = ReportsClient(plain).get_report_document(report_document_id=settlement_document_id).url
    assert url
    with httpx2.Client(timeout=30.0, follow_redirects=False) as client:
        partial = client.get(url, headers={"Range": "bytes=0-9"})

    assert partial.status_code == 206
    assert partial.headers["content-range"].startswith("bytes 0-9/")
    assert len(partial.content) == 10


@dataclass(frozen=True, slots=True)
class Listing:
    """A listing of the seller that the seller fulfils (channel DEFAULT), as the search answered it."""

    sku: str
    marketplace_id: str
    asin: str
    product_type: str
    quantity: int | None


@pytest.fixture(scope="module")
def seller_id(account: ProductionAccount) -> str:
    if account.seller_id is None:
        pytest.skip("the Listings Items tests need the seller id: set LIB_AMAZON_API_TEST_PRODUCTION_SELLER_ID")
    return account.seller_id


@pytest.fixture(scope="module")
def listings(plain: ReadOnlyTransport) -> ListingsItems20210801Client:
    return ListingsItems20210801Client(plain)


@pytest.fixture(scope="module")
def own_listing(listings: ListingsItems20210801Client, seller_id: str, participations: dict[str, Participation]) -> Listing:
    """A listing the seller fulfils, from the first Amazon store that holds one (searchListingsItems per store)."""
    included = [SearchListingsItemsIncludedData.SUMMARIES, SearchListingsItemsIncludedData.FULFILLMENT_AVAILABILITY]
    for marketplace_id in _stores(participations):
        answer = listings.search_listings_items(seller_id=seller_id, marketplace_ids=[marketplace_id], included_data=included, page_size=20)
        for item in answer.items or []:
            summary = next((s for s in item.summaries or [] if s.marketplace_id == marketplace_id and s.asin and s.product_type), None)
            fulfilled = next((f for f in item.fulfillment_availability or [] if f.fulfillment_channel_code == "DEFAULT"), None)
            if item.sku and summary is not None and summary.asin and summary.product_type and fulfilled is not None:
                return Listing(item.sku, marketplace_id, summary.asin, summary.product_type, fulfilled.quantity)
    pytest.skip("no Amazon store holds a listing the seller fulfils")


def _issue_codes(answer: ListingsItemSubmissionResponse) -> list[str]:
    return sorted(f"{issue.severity}:{issue.code}" for issue in answer.issues or [])


def test_a_stock_of_0_for_an_own_listing_validates_and_nothing_is_saved(listings: ListingsItems20210801Client, seller_id: str, own_listing: Listing) -> None:
    patch = PatchOperation(
        op=PatchOperationOp.REPLACE, path="/attributes/fulfillment_availability", value=[{"fulfillment_channel_code": "DEFAULT", "quantity": 0}]
    )

    answer = listings.patch_listings_item(
        seller_id=seller_id,
        sku=own_listing.sku,
        marketplace_ids=[own_listing.marketplace_id],
        body=ListingsItemPatchRequest(product_type=own_listing.product_type, patches=[patch]),
        mode=PatchListingsItemMode.VALIDATION_PREVIEW,
    )

    assert answer.status == ListingsItemSubmissionResponseStatus.VALID, _issue_codes(answer)
    after = listings.get_listings_item(
        seller_id=seller_id,
        sku=own_listing.sku,
        marketplace_ids=[own_listing.marketplace_id],
        included_data=[GetListingsItemIncludedData.FULFILLMENT_AVAILABILITY],
    )
    quantities = [f.quantity for f in after.fulfillment_availability or [] if f.fulfillment_channel_code == "DEFAULT"]
    assert quantities == [own_listing.quantity]


def test_a_new_offer_with_stock_0_is_validated_and_not_created(
    listings: ListingsItems20210801Client, seller_id: str, own_listing: Listing, participations: dict[str, Participation]
) -> None:
    sku = f"LIB-AMAZON-API-PREVIEW-{uuid.uuid4().hex[:8].upper()}"
    marketplace_id = own_listing.marketplace_id
    attributes: dict[str, JsonValue] = {
        "condition_type": [{"value": "new_new", "marketplace_id": marketplace_id}],
        "merchant_suggested_asin": [{"value": own_listing.asin, "marketplace_id": marketplace_id}],
        "fulfillment_availability": [{"fulfillment_channel_code": "DEFAULT", "quantity": 0}],
        "purchasable_offer": [
            {"marketplace_id": marketplace_id, "currency": participations[marketplace_id].currency, "our_price": [{"schedule": [{"value_with_tax": 999.0}]}]}
        ],
    }

    answer = listings.put_listings_item(
        seller_id=seller_id,
        sku=sku,
        marketplace_ids=[marketplace_id],
        body=ListingsItemPutRequest(
            product_type=own_listing.product_type, requirements=ListingsItemPutRequestRequirements.LISTING_OFFER_ONLY, attributes=attributes
        ),
        mode=PutListingsItemMode.VALIDATION_PREVIEW,
    )

    # VALID is a preview's answer; a submission Amazon queued to be saved answers ACCEPTED.
    assert answer.status == ListingsItemSubmissionResponseStatus.VALID, _issue_codes(answer)
    with pytest.raises(ApiError) as missing:
        listings.get_listings_item(seller_id=seller_id, sku=sku, marketplace_ids=[marketplace_id])
    assert missing.value.status == 404
