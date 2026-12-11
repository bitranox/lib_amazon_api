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
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sp_api_fakes import FakeClock, FakeServer, Recorded, Reply, running_server, unclosed_sockets

from lib_amazon_api.adapters.rate_limiter import RateLimiter
from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import TransportOverrides, create_document_transfer, create_transport
from lib_amazon_api.config import AmazonSettings
from lib_amazon_api.documents import FeedDocuments, ReportDocuments, gunzip_chunks
from lib_amazon_api.domain import AmazonApiError, DocumentError

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

TAB_REPORT = b"sku\tasin\tquantity\n" + b"".join(f"SKU-{n}\tB000TEST{n:02d}\t{n}\n".encode() for n in range(2000))
SETTINGS = AmazonSettings.model_validate(
    {
        "client_id": "amzn1.application-oa2-client.test",
        "client_secret": "client-secret-for-tests",
        "refresh_token": "Atzr|refresh-token-for-tests",
        "region": "EU",
        "token_cache": {"enabled": False},
        "http": {"request_timeout": 5.0, "lwa_timeout": 5.0, "max_retries": 0},
    }
)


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
    clock = FakeClock()
    overrides = TransportOverrides(endpoint=sp.url, lwa_url=sp.url + "/auth/o2/token", clock=clock, limiter=RateLimiter(clock=clock))
    transport = create_transport(SETTINGS, overrides=overrides)
    return FeedsClient(transport), ReportsClient(transport)


def _reports(sp: FakeServer) -> ReportDocuments:
    return ReportDocuments(reports=_clients(sp)[1], transfer=create_document_transfer(SETTINGS))


def _feeds(sp: FakeServer) -> FeedDocuments:
    return FeedDocuments(feeds=_clients(sp)[0], transfer=create_document_transfer(SETTINGS))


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
def test_feed_bytes_are_put_as_they_are(storage: FakeServer) -> None:
    with running_server(SpApi(storage.url)) as sp:
        _feeds(sp).upload(b'{"header": {}}', content_type="application/json; charset=UTF-8")

    assert _uploads(storage)[0].body == b'{"header": {}}'


@pytest.mark.os_agnostic
def test_a_plain_report_is_saved_as_it_is_stored(storage: FakeServer, tmp_path: Path) -> None:
    target = tmp_path / "report.tsv"
    with running_server(SpApi(storage.url)) as sp:
        written = _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target)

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
        _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target)

    assert victim.read_bytes() == b"precious user data"
    assert (planted.is_symlink(), planted.resolve()) == (True, victim.resolve())
    assert (target.is_symlink(), target.read_bytes()) == (False, TAB_REPORT)


@pytest.mark.os_posix
def test_a_saved_report_is_readable_by_its_owner_only(storage: FakeServer, tmp_path: Path) -> None:
    target = tmp_path / "report.tsv"
    with running_server(SpApi(storage.url)) as sp:
        _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target)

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

    def download(self, url: str) -> Iterator[bytes]:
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
        documents = ReportDocuments(reports=_clients(sp)[1], transfer=_InterleavedDownloads(contents))
        saves = [pool.submit(documents.save, "amzn1.spdoc.1.4.eu.DOC", target) for _ in contents]
        failures = [save.exception(timeout=30) for save in saves]

    # Windows refuses to replace a file while another rename replaces it: the later save then
    # raises PermissionError. Either way the target is one complete document, never a mix.
    refused = (PermissionError,) if sys.platform == "win32" else ()
    assert None in failures
    assert all(failure is None or isinstance(failure, refused) for failure in failures), failures
    assert target.read_bytes() in contents
    assert list(tmp_path.iterdir()) == [target]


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
        _feeds(sp).save_result("amzn1.tortuga.4.eu.RESULT", target)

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
        _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target)

    assert target.read_bytes() == b"yesterday's report"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.os_agnostic
def test_an_unknown_compression_is_refused_before_anything_is_downloaded(storage: FakeServer) -> None:
    with running_server(SpApi(storage.url, compression="ZSTD")) as sp, pytest.raises(DocumentError, match="compressed with ZSTD, which is not supported"):
        list(_reports(sp).chunks("amzn1.spdoc.1.4.eu.DOC"))

    assert storage.requests == []


@pytest.mark.os_agnostic
def test_a_refusing_storage_service_is_a_document_error_naming_only_the_status() -> None:
    with (
        running_server([Reply(status=403, body=b"<Error><Code>AccessDenied</Code></Error>")]) as storage,
        running_server(SpApi(storage.url)) as sp,
        pytest.raises(DocumentError) as caught,
    ):
        list(_reports(sp).chunks("amzn1.spdoc.1.4.eu.DOC"))

    assert caught.value.status == 403
    assert str(caught.value) == "the storage service answered the download with HTTP 403"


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
        with running_server(SpApi(storage.url)) as sp:
            overrides = TransportOverrides(endpoint=sp.url, lwa_url=sp.url + "/auth/o2/token", clock=clock, limiter=RateLimiter(clock=clock))
            with create_transport(SETTINGS, overrides=overrides) as transport, create_document_transfer(SETTINGS) as transfer:
                content = b"".join(ReportDocuments(reports=ReportsClient(transport), transfer=transfer).chunks("amzn1.spdoc.1.4.eu.DOC"))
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
        _reports(sp).save("amzn1.spdoc.1.4.eu.DOC", target)

    assert list(tmp_path.iterdir()) == []


def _best_gunzip_seconds(stored: bytes) -> float:
    best = float("inf")
    for _ in range(5):
        start = time.perf_counter()
        for _piece in gunzip_chunks([stored]):
            pass
        best = min(best, time.perf_counter() - start)
    return best


@pytest.mark.os_agnostic
def test_one_large_piece_takes_time_in_proportion_to_its_size() -> None:
    """Eight times the content in one piece takes about eight times as long, not sixty-four.

    Random bytes barely compress, so the compressed piece is as large as the content; a
    decompressor that copies the rest of the piece at every 64 KiB step grows with its square.
    """
    content = os.urandom(8 * 1024 * 1024)
    small, large = gzip.compress(content[: 1024 * 1024]), gzip.compress(content)

    ratio = _best_gunzip_seconds(large) / _best_gunzip_seconds(small)

    assert ratio < 20, f"8x the content took {ratio:.1f}x as long"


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
    """Peak traced memory for 8 MiB and 64 MiB documents, measured in a fresh interpreter."""
    small, large = _peak(8), _peak(64)

    assert (small["downloaded"], large["downloaded"]) == (8 * 1024 * 1024, 64 * 1024 * 1024)
    assert (small["uploaded"], large["uploaded"]) == (8 * 1024 * 1024, 64 * 1024 * 1024)
    for direction in ("download_peak", "upload_peak"):
        assert large[direction] < 2 * 1024 * 1024
        assert large[direction] - small[direction] < 256 * 1024
