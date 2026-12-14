"""A document call answered without what the download or upload needs is refused before the storage is asked."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from sp_api_fakes import FakeClock, FakeServer, Recorded, Reply, local_overrides, make_settings, running_server

from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import TransportOverrides, create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.documents import FeedDocuments, ReportDocuments
from lib_amazon_api.domain import DocumentError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SETTINGS = make_settings()
TOKEN = Reply(body=b'{"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}')


def _answering(document: dict[str, str]) -> Callable[[Recorded], Reply]:
    """Answer every document operation with ``document`` as its JSON body."""
    return lambda request: TOKEN if request.path == "/auth/o2/token" else Reply(body=json.dumps(document).encode())


@pytest.fixture
def storage() -> Iterator[FakeServer]:
    with running_server(lambda _request: Reply(body=b"content")) as server:
        yield server


def _helpers(sp: FakeServer) -> tuple[FeedDocuments, ReportDocuments]:
    transport = sp.owns(create_transport(SETTINGS, overrides=local_overrides(sp, sp, FakeClock())))
    transfer = sp.owns(create_document_transfer(SETTINGS, overrides=TransportOverrides(endpoint=sp.url)))
    policy = create_document_policy(SETTINGS)
    return (
        FeedDocuments(feeds=FeedsClient(transport), transfer=transfer, policy=policy),
        ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=policy),
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize("url", [None, ""], ids=["no-url", "empty-url"])
@pytest.mark.parametrize("how", ["report-download", "report-chunks", "feed-result"])
def test_a_document_answer_without_a_url_is_refused_before_the_storage_is_asked(storage: FakeServer, url: str | None, how: str) -> None:
    document = {"reportDocumentId": "RD-1", "feedDocumentId": "FD-1"} | ({} if url is None else {"url": url})
    with running_server(_answering(document)) as sp:
        feeds, reports = _helpers(sp)
        operation = "getFeedDocument" if how == "feed-result" else "getReportDocument"

        with pytest.raises(DocumentError, match=f"^{operation} answered without a url$"):
            if how == "report-download":
                reports.download("RD-1")
            elif how == "report-chunks":
                list(reports.chunks("RD-1"))
            else:
                list(feeds.result_chunks("FD-1"))

    assert storage.requests == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "document",
    [
        pytest.param({"url": "{storage}/upload"}, id="no-feed-document-id"),
        pytest.param({"feedDocumentId": "", "url": "{storage}/upload"}, id="empty-feed-document-id"),
        pytest.param({"feedDocumentId": "FD-1"}, id="no-url"),
        pytest.param({"feedDocumentId": "FD-1", "url": ""}, id="empty-url"),
    ],
)
def test_a_create_feed_document_answer_without_an_id_or_a_url_is_refused_before_the_upload(storage: FakeServer, document: dict[str, str]) -> None:
    answer = {key: value.replace("{storage}", storage.url) for key, value in document.items()}
    with running_server(_answering(answer)) as sp:
        feeds, _ = _helpers(sp)

        with pytest.raises(DocumentError, match=r"^createFeedDocument answered without a feedDocumentId and url$"):
            feeds.upload(b"content", content_type="application/octet-stream")

    assert storage.requests == []
