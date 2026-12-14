"""Feed and report documents against real local sockets: one server plays the SP-API, one the storage.

The SP-API fake hands out presigned URLs that point at the storage fake; the tests check what
reaches the storage (the bytes, the length, the content type, and no SP-API token) and what
comes back decoded.
"""

from __future__ import annotations

import gzip
import json
import os
import stat
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from cpu_cost import growth_ratio
from sp_api_fakes import FakeClock, FakeServer, Recorded, Reply, local_overrides, make_settings, running_server, unclosed_sockets

from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import TransportOverrides, create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.documents import FeedDocuments, ReportDocuments, gunzip_chunks
from lib_amazon_api.domain import AmazonApiError, DocumentError, DocumentLimits, NetworkError, RequestLimitError
from lib_amazon_api.schemas import iter_rows, parse_document
from lib_amazon_api.schemas.feeds.listings_feed_processing_report_schema_v2 import ListingsFeedProcessingReport
from lib_amazon_api.schemas.feeds.listings_feed_schema_v2 import Header, ListingsFeed, MessagesDelete
from lib_amazon_api.schemas.reports.vendor_sales_report import SalesByAsin, VendorSalesReport

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from lib_amazon_api.adapters.documents_http import HttpxDocumentTransfer
    from lib_amazon_api.config import AmazonSettings

_SPEC = Path(__file__).resolve().parent.parent / "spec" / "schemas"
TAB_REPORT = b"sku\tasin\tquantity\n" + b"".join(f"SKU-{n}\tB000TEST{n:02d}\t{n}\n".encode() for n in range(2000))
SETTINGS = make_settings()
POLICY = create_document_policy(SETTINGS)


class SpApi:
    """Answers the document operations, pointing every URL at ``storage_url``."""

    def __init__(self, storage_url: str, *, compression: str | None = None) -> None:
        self.storage_url = storage_url
        self.compression = compression

    def __call__(self, request: Recorded) -> Reply:
        if request.path == "/auth/o2/token":
            return Reply(body=b'{"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}')
        if request.path == "/feeds/2021-06-30/documents":
            return Reply(body=json.dumps({"feedDocumentId": "amzn1.tortuga.4.eu.FEED", "url": self.storage_url + "/upload?X-Amz-Signature=abc"}).encode())
        answer: dict[str, Any] = {"url": self.storage_url + "/download?X-Amz-Signature=abc"}
        if request.path.startswith("/reports/2021-06-30/documents/"):
            answer["reportDocumentId"] = request.path.rsplit("/", 1)[1]
        else:
            answer["feedDocumentId"] = request.path.rsplit("/", 1)[1]
        if self.compression is not None:
            answer["compressionAlgorithm"] = self.compression
        return Reply(body=json.dumps(answer).encode())


@pytest.fixture
def storage() -> Iterator[FakeServer]:
    with running_server(lambda _request: Reply(body=TAB_REPORT)) as server:
        yield server


def _clients(sp: FakeServer) -> tuple[FeedsClient, ReportsClient]:
    transport = sp.owns(create_transport(SETTINGS, overrides=local_overrides(sp, sp, FakeClock())))
    return FeedsClient(transport), ReportsClient(transport)


def _transfer(sp: FakeServer, settings: AmazonSettings = SETTINGS) -> HttpxDocumentTransfer:
    return sp.owns(create_document_transfer(settings, overrides=TransportOverrides(endpoint=sp.url)))


def _reports(sp: FakeServer) -> ReportDocuments:
    return ReportDocuments(reports=_clients(sp)[1], transfer=_transfer(sp), policy=POLICY)


def _feeds(sp: FakeServer) -> FeedDocuments:
    return FeedDocuments(feeds=_clients(sp)[0], transfer=_transfer(sp), policy=POLICY)


def _uploads(storage: FakeServer) -> list[Recorded]:
    return [request for request in storage.requests if request.method == "PUT"]


@pytest.mark.os_agnostic
def test_a_feed_file_is_put_with_its_length_and_content_type_and_no_sp_api_token(storage: FakeServer, tmp_path: Path) -> None:
    feed = tmp_path / "feed.tsv"
    feed.write_bytes(TAB_REPORT)
    with running_server(SpApi(storage.url)) as sp:
        document_id = _feeds(sp).upload(feed, content_type="text/tab-separated-values; charset=UTF-8")

        created = next(request for request in sp.requests if request.path == "/feeds/2021-06-30/documents")
        assert json.loads(created.body) == {"contentType": "text/tab-separated-values; charset=UTF-8"}
    (upload,) = _uploads(storage)
    assert document_id == "amzn1.tortuga.4.eu.FEED"
    assert (upload.path, upload.query) == ("/upload", [("X-Amz-Signature", "abc")])
    assert upload.body == TAB_REPORT
    assert upload.headers["content-length"] == str(len(TAB_REPORT))
    assert upload.headers["content-type"] == "text/tab-separated-values; charset=UTF-8"
    assert "transfer-encoding" not in upload.headers
    assert "x-amz-access-token" not in upload.headers


@pytest.mark.os_agnostic
@pytest.mark.parametrize("size", [None, len(TAB_REPORT)], ids=["spooled", "length-given"])
def test_a_feed_from_an_iterable_is_put_whole_with_its_length(storage: FakeServer, size: int | None) -> None:
    pieces = (TAB_REPORT[start : start + 1000] for start in range(0, len(TAB_REPORT), 1000))
    with running_server(SpApi(storage.url)) as sp:
        _feeds(sp).upload(pieces, content_type="text/tab-separated-values; charset=UTF-8", size=size)

    (upload,) = _uploads(storage)
    assert upload.body == TAB_REPORT
    assert upload.headers["content-length"] == str(len(TAB_REPORT))


@pytest.mark.os_agnostic
def test_an_upload_answer_that_cannot_be_decoded_is_a_network_error() -> None:
    # httpx2 reads and decodes the PUT's answer; a content-encoding that does not decode raises
    # DecodingError, which is no TransportError.
    with running_server([Reply(body=b"this is not gzip", headers={"content-encoding": "gzip"})]) as storage:
        transfer = storage.owns(create_document_transfer(SETTINGS, overrides=TransportOverrides(endpoint=storage.url)))
        with pytest.raises(NetworkError) as caught:
            transfer.upload(storage.url + "/upload", content_type="text/plain", chunks=[b"ab"], size=2)
    assert str(caught.value) == "document-upload got an answer that could not be read (DecodingError); the request may have been carried out"


@pytest.mark.os_agnostic
def test_feed_bytes_are_put_as_they_are(storage: FakeServer) -> None:
    with running_server(SpApi(storage.url)) as sp:
        _feeds(sp).upload(b'{"header": {}}', content_type="application/json; charset=UTF-8")

    assert _uploads(storage)[0].body == b'{"header": {}}'


@pytest.mark.os_agnostic
def test_a_plain_report_is_saved_as_it_is_stored(storage: FakeServer, tmp_path: Path) -> None:
    target = tmp_path / "report.tsv"
    with running_server(SpApi(storage.url)) as sp:
        written = _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target=target)

        assert sp.requests[-1].path == "/reports/2021-06-30/documents/amzn1.spdoc.1.4.eu.DOC"
    assert (written, target.read_bytes()) == (len(TAB_REPORT), TAB_REPORT)
    (download,) = storage.requests
    assert (download.method, download.path) == ("GET", "/download")
    assert "x-amz-access-token" not in download.headers
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.os_posix
def test_a_symlink_planted_at_a_predictable_partial_name_is_left_alone(storage: FakeServer, tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"precious user data")
    planted = tmp_path / f".report.tsv.{os.getpid()}.part"
    planted.symlink_to(victim)
    target = tmp_path / "report.tsv"
    with running_server(SpApi(storage.url)) as sp:
        _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target=target)

    assert victim.read_bytes() == b"precious user data"
    assert (planted.is_symlink(), planted.resolve()) == (True, victim.resolve())
    assert (target.is_symlink(), target.read_bytes()) == (False, TAB_REPORT)


@pytest.mark.os_posix
def test_a_saved_report_is_readable_by_its_owner_only(storage: FakeServer, tmp_path: Path) -> None:
    target = tmp_path / "report.tsv"
    with running_server(SpApi(storage.url)) as sp:
        _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target=target)

    assert stat.S_IMODE(target.stat().st_mode) == 0o600


class _InterleavedDownloads:
    """Hands each download its own content in two pieces and holds every download between them
    until all have sent their first piece, so concurrent saves are inside their files together."""

    def __init__(self, contents: Iterable[bytes]) -> None:
        self._contents = list(contents)
        self._lock = threading.Lock()
        self._between = threading.Barrier(len(self._contents), timeout=10)

    def upload(self, url: str, *, content_type: str, chunks: Iterable[bytes], size: int) -> None:
        raise AssertionError("not used")

    def download(self, url: str, *, start: int = 0, on_content_type: Callable[[str | None], None] | None = None) -> Iterator[bytes]:
        with self._lock:
            content = self._contents.pop()
        half = len(content) // 2
        yield content[:half]
        self._between.wait()
        yield content[half:]


@pytest.mark.os_agnostic
def test_two_threads_saving_one_target_leave_one_complete_file(storage: FakeServer, tmp_path: Path) -> None:
    # Pieces larger than the file buffer reach the disk while both saves are under way.
    contents = (b"A" * 256 * 1024, b"B" * 256 * 1024)
    target = tmp_path / "report.tsv"
    with running_server(SpApi(storage.url)) as sp, ThreadPoolExecutor(max_workers=len(contents)) as pool:
        documents = ReportDocuments(reports=_clients(sp)[1], transfer=_InterleavedDownloads(contents), policy=POLICY)
        saves = [pool.submit(documents.save, "amzn1.spdoc.1.4.eu.DOC", target=target) for _ in contents]
        failures = [save.exception(timeout=30) for save in saves]

    # Windows refuses to replace a file while another rename replaces it: the later save then
    # raises PermissionError. Either way the target is one complete document, never a mix.
    refused = (PermissionError,) if sys.platform == "win32" else ()
    assert None in failures
    assert all(failure is None or isinstance(failure, refused) for failure in failures), failures
    assert target.read_bytes() in contents
    assert list(tmp_path.iterdir()) == [target]


_CHARSETS = {
    "as-production-sends-it": ("text/plain; charset=UTF-8", "UTF-8"),
    "no-content-type": (None, None),
    "no-charset-parameter": ("text/plain", None),
    "quoted": ('text/plain; charset="utf-8"', "utf-8"),
    "mixed-case-parameter": ("text/plain; CharSet=ISO-8859-1", "ISO-8859-1"),
    "among-other-parameters": ("text/tab-separated-values; header=present; charset=windows-1252", "windows-1252"),
    "empty": ("text/plain; charset=", None),
}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("case", list(_CHARSETS))
def test_a_report_download_names_the_charset_the_storage_service_answered_with(case: str) -> None:
    content_type, charset = _CHARSETS[case]
    with running_server([Reply(body=TAB_REPORT, content_type=content_type)]) as storage, running_server(SpApi(storage.url)) as sp:
        with _reports(sp).download("amzn1.spdoc.1.4.eu.DOC") as content:
            assert (content.content_type, content.charset) == (content_type, charset)
            assert b"".join(content) == TAB_REPORT

        (download,) = storage.requests
    assert (download.method, download.path) == ("GET", "/download")


@pytest.mark.os_agnostic
def test_a_started_download_keeps_its_first_piece_when_saved(tmp_path: Path) -> None:
    stored = bytes(range(256)) * 1024  # four pieces of 64 KiB
    target = tmp_path / "report.bin"
    with (
        running_server([Reply(body=stored, content_type="application/octet-stream")]) as storage,
        running_server(SpApi(storage.url)) as sp,
        _reports(sp).download("amzn1.spdoc.1.4.eu.DOC") as content,
    ):
        written = content.save(target)

    assert (written, target.read_bytes() == stored, content.charset) == (len(stored), True, None)


@pytest.mark.os_agnostic
def test_an_empty_plain_report_downloads_as_no_bytes(tmp_path: Path) -> None:
    target = tmp_path / "report.tsv"
    with (
        running_server([Reply(body=b"", content_type="text/plain; charset=UTF-8")]) as storage,
        running_server(SpApi(storage.url)) as sp,
        _reports(sp).download("amzn1.spdoc.1.4.eu.DOC") as content,
    ):
        assert content.charset == "UTF-8"
        assert content.save(target) == 0

    assert target.read_bytes() == b""


@pytest.mark.os_agnostic
def test_a_gzip_report_names_its_charset_and_is_decompressed() -> None:
    stored = gzip.compress(TAB_REPORT)
    with (
        running_server([Reply(body=stored, content_type="text/plain; charset=UTF-8")]) as storage,
        running_server(SpApi(storage.url, compression="GZIP")) as sp,
        _reports(sp).download("amzn1.spdoc.1.4.eu.DOC") as content,
    ):
        assert (content.charset, b"".join(content)) == ("UTF-8", TAB_REPORT)


@pytest.mark.os_agnostic
def test_a_download_left_unread_releases_its_connection_when_closed() -> None:
    big = TAB_REPORT * 8

    def use() -> None:
        with (
            running_server([Reply(body=big)]) as storage,
            running_server(SpApi(storage.url)) as sp,
            create_transport(SETTINGS, overrides=local_overrides(sp, sp, FakeClock())) as transport,
            create_document_transfer(SETTINGS, overrides=TransportOverrides(endpoint=sp.url)) as transfer,
            ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=POLICY).download("amzn1.spdoc.1.4.eu.DOC") as content,
        ):
            assert len(next(content)) == 64 * 1024

    assert unclosed_sockets(use) == []


@pytest.mark.os_agnostic
def test_a_closed_download_reads_no_further() -> None:
    with running_server([Reply(body=TAB_REPORT * 8)]) as storage, running_server(SpApi(storage.url)) as sp:
        content = _reports(sp).download("amzn1.spdoc.1.4.eu.DOC")
        first = next(content)
        content.close()

        assert (len(first), list(content)) == (64 * 1024, [])


@pytest.mark.os_agnostic
def test_a_gzip_report_is_decompressed_on_the_way(tmp_path: Path) -> None:
    stored = gzip.compress(TAB_REPORT)
    with (
        running_server(lambda _request: Reply(body=stored, headers={"content-encoding": "gzip"})) as storage,
        running_server(SpApi(storage.url, compression="GZIP")) as sp,
    ):
        assert b"".join(_reports(sp).chunks("amzn1.spdoc.1.4.eu.DOC")) == TAB_REPORT


@pytest.mark.os_agnostic
def test_a_feed_processing_report_is_downloaded_and_decompressed(tmp_path: Path) -> None:
    stored = gzip.compress(b'{"processingSummary": {"messagesProcessed": 1}}')
    target = tmp_path / "result.json"
    with running_server([Reply(body=stored)]) as storage, running_server(SpApi(storage.url, compression="GZIP")) as sp:
        _feeds(sp).save_result("amzn1.tortuga.4.eu.RESULT", target=target)

        assert sp.requests[-1].path == "/feeds/2021-06-30/documents/amzn1.tortuga.4.eu.RESULT"
    assert target.read_bytes() == b'{"processingSummary": {"messagesProcessed": 1}}'


@pytest.mark.os_agnostic
def test_a_report_cut_short_leaves_the_existing_file_and_no_partial_one(tmp_path: Path) -> None:
    target = tmp_path / "report.tsv"
    target.write_bytes(b"yesterday's report")
    stored = gzip.compress(TAB_REPORT)[:-20]
    with (
        running_server([Reply(body=stored)]) as storage,
        running_server(SpApi(storage.url, compression="GZIP")) as sp,
        pytest.raises(DocumentError, match="cut short"),
    ):
        _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target=target)

    assert target.read_bytes() == b"yesterday's report"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.os_agnostic
def test_an_unknown_compression_is_refused_before_anything_is_downloaded(storage: FakeServer) -> None:
    with running_server(SpApi(storage.url, compression="ZSTD")) as sp, pytest.raises(DocumentError, match="compressed with ZSTD, which is not supported"):
        list(_reports(sp).chunks("amzn1.spdoc.1.4.eu.DOC"))

    assert storage.requests == []


@pytest.mark.os_agnostic
def test_an_unknown_compression_reaches_the_refusal_escaped_and_cut(storage: FakeServer) -> None:
    named = "ZSTD\r\nINFO forged\x1b[2J" + "Z" * 5_000

    with running_server(SpApi(storage.url, compression=named)) as sp, pytest.raises(DocumentError) as caught:
        list(_reports(sp).chunks("amzn1.spdoc.1.4.eu.DOC"))

    assert str(caught.value).isprintable()
    assert "ZSTD\\u000d\\u000aINFO forged\\u001b[2J" in str(caught.value)
    assert len(str(caught.value)) < 2_000


@pytest.mark.os_agnostic
def test_a_refusing_storage_service_is_a_document_error_naming_only_the_status() -> None:
    # A 403 gets one fresh URL (it may have expired early); the second 403 is raised.
    refusal = Reply(status=403, body=b"<Error><Code>AccessDenied</Code></Error>")
    with running_server([refusal, refusal]) as storage, running_server(SpApi(storage.url)) as sp:
        with pytest.raises(DocumentError) as caught:
            list(_reports(sp).chunks("amzn1.spdoc.1.4.eu.DOC"))
        asked = [request.path for request in sp.requests if request.path.startswith("/reports/")]

    assert caught.value.status == 403
    assert str(caught.value) == "the storage service answered the download with HTTP 403"
    assert (len(asked), len(storage.requests)) == (2, 2)


@pytest.mark.os_agnostic
def test_a_refused_upload_is_a_document_error() -> None:
    with (
        running_server([Reply(status=501, body=b"<Error/>")]) as refusing,
        running_server(SpApi(refusing.url)) as sp,
        pytest.raises(DocumentError, match="upload with HTTP 501"),
    ):
        _feeds(sp).upload(b"x", content_type="text/plain")


@pytest.mark.os_agnostic
def test_a_document_url_to_another_host_in_clear_text_is_refused() -> None:
    with running_server(SpApi("http://192.0.2.1:9")) as sp, pytest.raises(DocumentError, match="must be an https URL"):
        list(_reports(sp).chunks("amzn1.spdoc.1.4.eu.DOC"))


@pytest.mark.os_agnostic
def test_a_feed_upload_url_to_another_host_in_clear_text_is_refused_before_connecting() -> None:
    with running_server(SpApi("http://192.0.2.1:9")) as sp, pytest.raises(AmazonApiError) as refused:
        _feeds(sp).upload(b"sku\tprice\n", content_type="text/tab-separated-values; charset=UTF-8")

    assert (type(refused.value), str(refused.value)) == (DocumentError, "a document URL must be an https URL (http only for a loopback host)")


@pytest.mark.os_agnostic
def test_closing_the_document_transfer_releases_its_connections(storage: FakeServer) -> None:
    def use() -> None:
        clock = FakeClock()
        with (
            running_server(SpApi(storage.url)) as sp,
            create_transport(SETTINGS, overrides=local_overrides(sp, sp, clock)) as transport,
            create_document_transfer(SETTINGS, overrides=TransportOverrides(endpoint=sp.url)) as transfer,
        ):
            content = b"".join(ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=POLICY).chunks("amzn1.spdoc.1.4.eu.DOC"))
            assert content == TAB_REPORT

    assert unclosed_sockets(use) == []


@pytest.mark.os_agnostic
def test_gzip_members_are_read_one_after_the_other() -> None:
    stored = gzip.compress(b"first\n") + gzip.compress(b"second\n")

    assert b"".join(gunzip_chunks([stored[:5], stored[5:]])) == b"first\nsecond\n"


@pytest.mark.os_agnostic
def test_content_that_is_not_gzip_is_refused() -> None:
    with pytest.raises(DocumentError, match="not valid gzip"):
        list(gunzip_chunks([b"plain text, not gzip"]))


@pytest.mark.os_agnostic
def test_each_decompressed_piece_is_at_most_64_kib() -> None:
    stored = gzip.compress(bytes(8 * 1024 * 1024))

    sizes = [len(piece) for piece in gunzip_chunks([stored])]

    assert sum(sizes) == 8 * 1024 * 1024
    assert max(sizes) == 64 * 1024


@pytest.mark.os_agnostic
@pytest.mark.parametrize("chunks", [[], [b""]], ids=["no-piece", "one-empty-piece"])
def test_empty_content_declared_gzip_is_refused(chunks: list[bytes]) -> None:
    with pytest.raises(DocumentError, match="declared GZIP but is empty"):
        list(gunzip_chunks(chunks))


@pytest.mark.os_agnostic
def test_an_empty_gzip_report_is_refused_and_no_file_is_written(tmp_path: Path) -> None:
    target = tmp_path / "report.tsv"
    with (
        running_server([Reply(body=b"")]) as storage,
        running_server(SpApi(storage.url, compression="GZIP")) as sp,
        pytest.raises(DocumentError, match="declared GZIP but is empty"),
    ):
        _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target=target)

    assert list(tmp_path.iterdir()) == []


def _gunzip(stored: bytes) -> Callable[[], object]:
    def run() -> None:
        for _piece in gunzip_chunks([stored]):
            pass

    return run


@pytest.mark.os_agnostic
def test_one_large_piece_costs_about_the_same_cpu_time_per_byte_as_a_small_one() -> None:
    """A piece eight times larger costs about as much per byte, not eight times as much.

    Random bytes barely compress, so the compressed piece is as large as the content; a
    decompressor that copies the rest of the piece at every 64 KiB step costs per byte in
    proportion to the piece. Measured in this thread's CPU time (``cpu_cost``), which a loaded
    host does not inflate the way it does wall-clock time: linear decompression reads about 1,
    the copying one about 8.
    """
    content = os.urandom(8 * 1024 * 1024)
    small, large = gzip.compress(content[: 1024 * 1024], compresslevel=1), gzip.compress(content, compresslevel=1)

    ratio = growth_ratio(_gunzip(small), len(small), _gunzip(large), len(large))

    assert ratio < 3, f"8x the content in one piece cost {ratio:.2f}x as much CPU time per byte"


_SRC = Path(__file__).resolve().parent.parent / "src"


def _peak(size_mib: int) -> dict[str, int]:
    # The child imports the tree under test, not whatever copy the venv's install points at.
    tree = os.pathsep.join([str(_SRC), os.environ.get("PYTHONPATH", "")])
    done = subprocess.run(
        [sys.executable, "-m", "document_memory_probe"],
        cwd=Path(__file__).parent,
        env={**os.environ, "DOCUMENT_PROBE_MIB": str(size_mib), "PYTHONPATH": tree},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, int | str] = json.loads(done.stdout)
    library = result.pop("library")
    assert Path(str(library)).resolve().is_relative_to(_SRC.resolve())
    return {name: int(value) for name, value in result.items()}


@pytest.mark.os_agnostic
def test_memory_stays_flat_whatever_the_document_size() -> None:
    """How far traced memory rises during each transfer of an 8 MiB and a 64 MiB document.

    Measured in a fresh interpreter, per transfer, above the level traced memory had when it
    started, so what earlier steps left alive (a level that differs between regular and
    free-threaded builds, not between sizes) is not counted.

    The resumed and the skipped download each break off halfway and continue, from a storage
    service that answers the Range and from one that sends everything again. A JSON report of
    that size is read row by row into its typed model (about 14,000 and 111,000 rows), and a
    listings feed of 2,048 and 16,384 messages is uploaded from a generator of messages.
    """
    small, large = _peak(8), _peak(64)

    for moved in ("downloaded", "uploaded", "resumed", "skipped"):
        assert (small[moved], large[moved]) == (8 * 1024 * 1024, 64 * 1024 * 1024), moved
    assert (small["rows_read"], large["rows_read"]) == (small["rows_written"], large["rows_written"])
    assert large["rows_read"] > 7 * small["rows_read"] > 7 * 10000
    assert large["feed_uploaded"] > 7 * small["feed_uploaded"] > 7 * 100000
    for direction in ("download_peak", "upload_peak", "resumed_peak", "skipped_peak", "rows_peak", "feed_peak"):
        assert large[direction] < 2 * 1024 * 1024, direction
        assert large[direction] - small[direction] < 256 * 1024, direction


_SALES_JSON = (
    b'{"reportSpecification": {"reportType": "GET_VENDOR_SALES_REPORT"}, '
    b'"salesByAsin": [{"asin": "B0EXAMPLE1", "shippedUnits": 3}, {"asin": "B0EXAMPLE2", "shippedUnits": 4}]}'
)


@pytest.mark.os_agnostic
def test_a_json_report_downloads_into_its_model_whole_and_row_by_row() -> None:
    stored = gzip.compress(_SALES_JSON)
    with (
        running_server([Reply(body=stored, content_type="application/json; charset=UTF-8")] * 2) as storage,
        running_server(SpApi(storage.url, compression="GZIP")) as sp,
    ):
        reports = _reports(sp)
        with reports.download("amzn1.spdoc.1.4.eu.DOC") as content:
            whole = content.parse(VendorSalesReport)
        with reports.download("amzn1.spdoc.1.4.eu.DOC") as content:
            rows = [(part.name, getattr(part.value, "asin", None)) for part in content.rows(VendorSalesReport)]

    assert [(row.asin, row.shipped_units) for row in whole.sales_by_asin or []] == [("B0EXAMPLE1", 3), ("B0EXAMPLE2", 4)]
    assert rows == [("report_specification", None), ("sales_by_asin", "B0EXAMPLE1"), ("sales_by_asin", "B0EXAMPLE2")]


@pytest.mark.os_agnostic
def test_the_document_limits_reach_the_parse_from_the_settings() -> None:
    settings = make_settings(documents={"max_document_bytes": len(_SALES_JSON) - 1, "max_row_bytes": 30})
    with running_server([Reply(body=_SALES_JSON)] * 2) as storage, running_server(SpApi(storage.url)) as sp:
        reports = ReportDocuments(reports=_clients(sp)[1], transfer=_transfer(sp, settings), policy=create_document_policy(settings))
        with reports.download("amzn1.spdoc.1.4.eu.DOC") as content:
            assert content.limits == DocumentLimits(max_document_bytes=len(_SALES_JSON) - 1, max_row_bytes=30)
            with pytest.raises(DocumentError, match="max_document_bytes"):
                content.parse(VendorSalesReport)
        with (
            reports.download("amzn1.spdoc.1.4.eu.DOC") as content,
            pytest.raises(DocumentError, match="the member report_specification is longer than 30 bytes"),
        ):
            list(content.rows(VendorSalesReport))


@pytest.mark.os_agnostic
def test_a_report_declared_in_a_single_byte_charset_is_read_with_it() -> None:
    stored = b'{"salesByAsin": [{"asin": "Caf\xe9"}]}'
    with (
        running_server([Reply(body=stored, content_type="application/json; charset=windows-1252")]) as storage,
        running_server(SpApi(storage.url)) as sp,
        _reports(sp).download("amzn1.spdoc.1.4.eu.DOC") as content,
    ):
        assert [part.value for part in content.rows(VendorSalesReport)] == [SalesByAsin(asin="Café")]


@pytest.mark.os_agnostic
def test_a_feed_processing_report_parses_through_the_same_functions_over_its_chunks() -> None:
    example = (_SPEC / "feeds" / "listings-feed-processing-report-schema-v2.example.json").read_bytes()
    with running_server([Reply(body=gzip.compress(example))] * 2) as storage, running_server(SpApi(storage.url, compression="GZIP")) as sp:
        feeds = _feeds(sp)
        report = parse_document(feeds.result_chunks("amzn1.tortuga.4.eu.RESULT"), model=ListingsFeedProcessingReport)
        names = [part.name for part in iter_rows(feeds.result_chunks("amzn1.tortuga.4.eu.RESULT"), model=ListingsFeedProcessingReport)]

    assert report.summary is not None
    assert names.count("issues") == len(report.issues or [])


def _listings_header() -> Header:
    return Header(seller_id="A1EXAMPLE")


@pytest.mark.os_agnostic
def test_a_listings_feed_is_uploaded_as_json_built_from_its_models(storage: FakeServer) -> None:
    feed = ListingsFeed.model_validate_json((_SPEC / "feeds" / "listings-feed-schema-v2.example.json").read_bytes())
    with running_server(SpApi(storage.url)) as sp:
        document_id = _feeds(sp).upload_listings_feed(feed.header, messages=feed.messages)

        created = next(request for request in sp.requests if request.path == "/feeds/2021-06-30/documents")
        assert json.loads(created.body) == {"contentType": "application/json; charset=UTF-8"}
    (upload,) = _uploads(storage)
    assert document_id == "amzn1.tortuga.4.eu.FEED"
    assert upload.headers["content-type"] == "application/json; charset=UTF-8"
    assert ListingsFeed.model_validate_json(upload.body) == feed


@pytest.mark.os_agnostic
def test_a_listings_feed_with_a_message_outside_its_limits_sends_nothing(storage: FakeServer) -> None:
    messages = [MessagesDelete(message_id=1, sku="SKU-1"), MessagesDelete(message_id=2, sku="")]
    with running_server(SpApi(storage.url)) as sp:
        with pytest.raises(RequestLimitError, match=r"JSON_LISTINGS_FEED: MessagesDelete.sku must be at least 1 character long"):
            _feeds(sp).upload_listings_feed(_listings_header(), messages=messages)

        assert sp.requests == []
    assert storage.requests == []
