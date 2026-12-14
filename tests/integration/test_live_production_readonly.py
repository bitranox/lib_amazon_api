"""Read-only calls against a seller's live production account.

They run only when :mod:`production_credentials` finds an account (two environment variables) and
skip otherwise, like every integration test without its credentials. Each client sends through a
:class:`production_credentials.ReadOnlyTransport`, so an operation that is not a GET is refused
before it leaves the process.

The account's data changes between runs, so no test expects a value: each asserts the names of the
fields an answer carries, how the library behaves, or what the storage service answers. A test
whose data the account does not hold at the moment (no order in the last 30 days, no finished
settlement report) skips and says so.

A full run sends ten SP-API calls (getReportDocument three times, getOrders and getOrderAddress
twice, the rest once), three Tokens API requests, three Login with Amazon requests (the token cache
is off, so each transport asks once) and two downloads. The module-scoped fixtures ask once and
share the answer, and the process-wide rate limiter spaces the calls by each operation's limits
from the models.
"""

from __future__ import annotations

import logging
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


@pytest.fixture(scope="module")
def participations(plain: ReadOnlyTransport) -> dict[str, str]:
    """The marketplaces the seller participates in, id to domain name (one getMarketplaceParticipations)."""
    answer = SellersClient(plain).get_marketplace_participations()
    return {
        entry.marketplace.id_: entry.marketplace.domain_name or ""
        for entry in answer.payload or []
        if entry.marketplace is not None and entry.marketplace.id_ is not None and entry.participation is not None and entry.participation.is_participating
    }


@pytest.fixture(scope="module")
def marketplace_ids(participations: dict[str, str]) -> list[str]:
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


def test_every_amazon_store_the_seller_participates_in_is_in_the_library_s_table_for_its_region(
    account: ProductionAccount, participations: dict[str, str]
) -> None:
    # A seller also participates in "Non-Amazon" marketplaces (measured: domains such as
    # si-prod-marketplace-de.stores.amazon.de), ids of their own for sales outside Amazon that the
    # library's table of stores does not hold. The stores are the ones served at www.amazon.<tld>.
    stores = sorted(marketplace_id for marketplace_id, domain in participations.items() if domain.startswith("www.amazon."))
    assert stores, "the seller participates in no Amazon store"
    regions = {marketplace_id: resolve_marketplace(marketplace_id).region for marketplace_id in stores}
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
