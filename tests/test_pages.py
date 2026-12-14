"""The ``iter_*_pages`` methods: which parameters a later page is sent with.

Most operations take the first call's parameters again with the next-page token. A few say in
their model that the token goes alone ("include this token as the only parameter"); the
generator reads that text and their pagers send later pages with the token and the parameters
the model requires only.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from generate import GENERATED_FILES, build_file
from generator_harness import RecordingTransport, answer

from lib_amazon_api.apis.aplus_content_2020_11_01 import AplusContentClient
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient

SPEC_MODELS = Path(__file__).resolve().parent.parent / "spec" / "models"


@pytest.mark.os_agnostic
def test_the_operations_whose_token_goes_alone_are_read_from_the_model_text() -> None:
    found = {operation for relative in GENERATED_FILES for operation in build_file(SPEC_MODELS, relative, commit="0" * 40).report.token_alone}

    assert found == {"getReports", "getFeeds", "searchContentDocuments", "listContentDocumentAsinRelations", "searchContentPublishRecords"}


@pytest.mark.os_agnostic
def test_a_later_get_reports_page_carries_the_token_alone() -> None:
    transport = RecordingTransport([answer(200, {"reports": [], "nextToken": "T1"}), answer(200, {"reports": []})])

    pages = list(ReportsClient(transport).iter_get_reports_pages(report_types=["GET_MERCHANT_LISTINGS_ALL_DATA"], page_size=10))

    assert len(pages) == 2
    assert [request.query for request in transport.requests] == [
        (("reportTypes", "GET_MERCHANT_LISTINGS_ALL_DATA"), ("pageSize", "10")),
        (("nextToken", "T1"),),
    ]


@pytest.mark.os_agnostic
def test_a_token_that_goes_alone_still_keeps_the_parameters_the_model_requires() -> None:
    transport = RecordingTransport([answer(200, {"asinMetadataSet": [], "nextPageToken": "P2"}), answer(200, {"asinMetadataSet": []})])

    list(
        AplusContentClient(transport).iter_list_content_document_asin_relations_pages(
            content_reference_key="KEY1", marketplace_id="A1PA6795UKMFR9", asin_set=["B000TEST01"]
        )
    )

    first, second = transport.requests
    assert ("asinSet", "B000TEST01") in first.query
    assert (second.path, second.query) == (first.path, (("marketplaceId", "A1PA6795UKMFR9"), ("pageToken", "P2")))


@pytest.mark.os_agnostic
def test_other_pagers_send_the_first_call_s_parameters_again() -> None:
    transport = RecordingTransport([answer(200, {"items": [], "pagination": {"nextToken": "N2"}}), answer(200, {"items": []})])

    list(CatalogItems20220401Client(transport).iter_search_catalog_items_pages(marketplace_ids=["A1PA6795UKMFR9"], keywords=["shoe"]))

    assert set(transport.requests[1].query) == {("marketplaceIds", "A1PA6795UKMFR9"), ("keywords", "shoe"), ("pageToken", "N2")}


@pytest.mark.os_agnostic
def test_a_pager_stops_when_an_answer_names_a_token_it_already_sent() -> None:
    # A -> B -> A would otherwise ask for the same pages for ever.
    answers: list[object] = [{"items": [], "pagination": {"nextToken": token}} for token in ("A", "B", "A", "C")]
    transport = RecordingTransport([answer(200, body) for body in answers] + [answer(200, {"items": []})])

    pages = list(CatalogItems20220401Client(transport).iter_search_catalog_items_pages(marketplace_ids=["A1PA6795UKMFR9"], keywords=["shoe"]))

    assert len(pages) == 3
    assert [dict(request.query).get("pageToken") for request in transport.requests] == [None, "A", "B"]


@pytest.mark.os_agnostic
def test_a_pager_stops_when_an_answer_repeats_the_token_just_sent() -> None:
    answers: list[object] = [{"items": [], "pagination": {"nextToken": token}} for token in ("A", "A")]
    transport = RecordingTransport([answer(200, body) for body in answers] + [answer(200, {"items": []})])

    pages = list(CatalogItems20220401Client(transport).iter_search_catalog_items_pages(marketplace_ids=["A1PA6795UKMFR9"], keywords=["shoe"]))

    assert len(pages) == 2
