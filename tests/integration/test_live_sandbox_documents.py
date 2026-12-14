"""Report and feed documents against the sandbox: the download through the library, and what the
storage service's headers say.

The sandbox's ``getReportDocument`` answers its static entries with plain CloudFront URLs (no
presigned query string) in front of S3. The library downloads them; an event hook on the httpx2
client the library is given records the response headers, the evidence for two open questions:
whether ``Content-Type`` names a charset, and whether the storage service honours a ``Range``
request (a resumed download). Production URLs are presigned S3 URLs; what they answer is
unverified until a production run.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx2
import pytest

from lib_amazon_api.adapters.documents_http import HttpxDocumentTransfer
from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import create_document_policy
from lib_amazon_api.config import AmazonSettings
from lib_amazon_api.documents import FeedDocuments, ReportDocuments
from lib_amazon_api.domain import Region
from lib_amazon_api.domain.errors import DocumentError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from lib_amazon_api.adapters.sp_api_transport import SpApiTransport
    from lib_amazon_api.domain import GrantlessScope

pytestmark = [pytest.mark.integration, pytest.mark.local_only, pytest.mark.os_agnostic]

#: A static entry of reports_2021-06-30 getReportDocument: a merchant listings report, tab-separated.
LISTINGS_REPORT = "0356cf79-b8b0-4226-b4b9-0ee058ea5760"
#: The bundled [amazon.documents] defaults: retries and parse limits.
POLICY = create_document_policy(AmazonSettings())


class _Headers:
    """Records the status and headers of every response the httpx2 client receives."""

    def __init__(self) -> None:
        self.seen: list[tuple[int, httpx2.Headers]] = []

    def __call__(self, response: httpx2.Response) -> None:
        self.seen.append((response.status_code, response.headers))


@pytest.fixture
def recorded() -> _Headers:
    return _Headers()


@pytest.fixture
def transfer(recorded: _Headers) -> Iterator[HttpxDocumentTransfer]:
    client = httpx2.Client(timeout=30.0, follow_redirects=False, event_hooks={"response": [recorded]})
    with HttpxDocumentTransfer(timeout=30.0, loopback=False, client=client) as opened:
        yield opened


@pytest.fixture
def reports(sandbox_transports: Callable[[Region, GrantlessScope | None], SpApiTransport]) -> ReportsClient:
    return ReportsClient(sandbox_transports(Region.NA, None))


def test_a_report_downloads_through_the_library_and_its_content_type_names_no_charset(
    reports: ReportsClient, transfer: HttpxDocumentTransfer, recorded: _Headers
) -> None:
    content = b"".join(ReportDocuments(reports=reports, transfer=transfer, policy=POLICY).chunks(LISTINGS_REPORT))

    status, headers = recorded.seen[-1]
    assert status == 200
    assert content.startswith(b"seller-sku\tasin1\titem-name\t")
    assert int(headers["content-length"]) == len(content)
    # Evidence for the charset question: the sandbox's storage sends a bare media type.
    assert headers["content-type"] == "text/plain"
    assert headers["accept-ranges"] == "bytes"


def test_the_storage_service_answers_a_range_request_with_206(reports: ReportsClient, recorded: _Headers) -> None:
    url = reports.get_report_document(report_document_id=LISTINGS_REPORT).url
    assert url is not None
    with httpx2.Client(timeout=30.0, follow_redirects=False, event_hooks={"response": [recorded]}) as client:
        partial = client.get(url, headers={"Range": "bytes=10-109"})
        whole = client.get(url)

    assert partial.status_code == 206
    assert partial.headers["content-range"] == f"bytes 10-109/{len(whole.content)}"
    assert partial.content == whole.content[10:110]


def test_the_sandbox_s_feed_document_url_refuses_an_upload(
    sandbox_transports: Callable[[Region, GrantlessScope | None], SpApiTransport], transfer: HttpxDocumentTransfer
) -> None:
    # createFeedDocument's static answer hands out a read-only CloudFront URL, so an upload cannot
    # be tested against the sandbox: the storage service refuses the PUT.
    feeds = FeedDocuments(feeds=FeedsClient(sandbox_transports(Region.NA, None)), transfer=transfer, policy=POLICY)

    with pytest.raises(DocumentError, match="HTTP 403"):
        feeds.upload(b"sku\tprice\nSKU-1\t1.00\n", content_type="text/tab-separated-values; charset=UTF-8")
