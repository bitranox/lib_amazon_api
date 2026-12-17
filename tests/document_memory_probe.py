"""Run in a fresh interpreter by test_documents: peak memory of downloads and an upload.

Usage: ``DOCUMENT_PROBE_MIB=<MiB> python -m document_memory_probe``. Starts its own SP-API and storage servers on
127.0.0.1, in a child process (the same module with ``DOCUMENT_PROBE_SERVE``): traced memory
counts every thread of a process, and on a free-threaded interpreter a server thread runs truly
beside the client, so in-process servers put their own buffers into the measured window at
random (rises from -419 KB to +426 KB were measured for one document size). For the same reason
the library's own worker threads are waited for before a document flows (:class:`_WorkersEnded`).
The storage server makes the gzip report on the fly and reads an upload in pieces, so the servers
hold no document either. Two more downloads of a plain report break off in the
middle and are continued: one from a storage service that answers the Range with a 206, one
from one that ignores it and sends everything again. A JSON report of that size (rows copied from
Amazon's example, made on the fly) is read row by row into its typed model, and a listings
feed of one message per 4 KiB of that size is uploaded from a generator of messages. Prints one
JSON object: the bytes each download and the upload moved, the rows written and read, how far
the traced memory rose above its level at the start of each (its peak minus that level), and the file the library was imported from (so the caller can tell it
measured the tree under test).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import tracemalloc
import urllib.parse
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, TypeVar

import lib_amazon_api
from lib_amazon_api.adapters.clock import SystemClock
from lib_amazon_api.adapters.rate_limiter import RateLimiter
from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import TransportOverrides, create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.config import AmazonSettings
from lib_amazon_api.documents import FeedDocuments, ReportDocuments
from lib_amazon_api.schemas import report_model
from lib_amazon_api.schemas.feeds.listings_feed_schema_v2 import Header, MessagesDelete

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from lib_amazon_api.application.ports import OperationRequest, OperationTransport, RawResponse

_T = TypeVar("_T")

_PIECE = 64 * 1024
_MIB = 1024 * 1024
_SPEC = Path(__file__).resolve().parent.parent / "spec" / "schemas"
_SALES = json.loads((_SPEC / "reports" / "sellerSalesAndTrafficReport.json").read_text(encoding="utf-8"))["examples"][0]
_ROW = json.dumps(_SALES["salesAndTrafficByAsin"][0]).encode()
_HEAD = b'{"reportSpecification": ' + json.dumps(_SALES["reportSpecification"]).encode() + b', "salesAndTrafficByAsin": ['
# One feed message per this many bytes of the probe size.
_BYTES_PER_MESSAGE = 4096


class _Storage(BaseHTTPRequestHandler):
    uploaded: ClassVar[list[int]] = []
    rows: ClassVar[list[int]] = []

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class names it so
        """Stay silent."""

    def do_GET(self) -> None:
        """Send ``size`` zero bytes as gzip, made piece by piece; the connection end marks the end."""
        if self.path == "/stats":
            body = json.dumps({"uploaded": _Storage.uploaded, "rows": _Storage.rows}).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        size = int(query["size"][0])
        if "rows" in query:
            self._rows(size)
            return
        if "plain" in query:
            self._plain(size, ignore_range="ignore" in query)
            return
        self.send_response(200)
        self.end_headers()
        deflater = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
        for _ in range(size // _PIECE):
            self.wfile.write(deflater.compress(bytes(_PIECE)))
        self.wfile.write(deflater.flush())

    def _rows(self, size: int) -> None:
        """Send a JSON report of about ``size`` bytes, one row after the other; the connection end marks the end.

        Plain, not gzip: a deflater over rows this repetitive hands out output in bursts, and the
        server's bursts (traced in this process too) would be counted against the reader.

        The rows go out in writes of about 64 KiB, as a storage service sends them, never one
        write per row: a reader that keeps pace with small writes receives one row per socket
        read, and the client's buffers for a full read then appear only in the runs where the
        reader happened to fall behind once, so the peak would measure thread timing rather than
        the document. Full writes give the reader full reads in every run, the largest it can
        receive. The one block of rows this sends again and again is the same size for every
        document size.
        """
        self.send_response(200)
        self.send_header("content-type", "application/json; charset=UTF-8")
        self.end_headers()
        count = size // (len(_ROW) + 1)
        per_write = _PIECE // (len(_ROW) + 1)
        block = (b"," + _ROW) * per_write
        self.wfile.write(_HEAD + _ROW)
        for _ in range((count - 1) // per_write):
            self.wfile.write(block)
        self.wfile.write((b"," + _ROW) * ((count - 1) % per_write) + b"]}")
        _Storage.rows.append(count)

    def _plain(self, size: int, *, ignore_range: bool) -> None:
        """Send ``size`` zero bytes with their length; a request without Range is cut off after half of them."""
        found = re.fullmatch(r"bytes=([0-9]+)-", self.headers.get("range", ""))
        start = int(found.group(1)) if found and not ignore_range else 0
        self.send_response(206 if start else 200)
        if start:
            self.send_header("content-range", f"bytes {start}-{size - 1}/{size}")
        self.send_header("content-length", str(size - start))
        self.end_headers()
        end = size // 2 if found is None else size
        for offset in range(start, end, _PIECE):
            self.wfile.write(bytes(min(_PIECE, end - offset)))
        if end < size:
            self.wfile.flush()
            self.close_connection = True

    def do_PUT(self) -> None:
        """Read the body in pieces and count it."""
        remaining = int(self.headers["content-length"])
        count = 0
        while remaining:
            piece = self.rfile.read(min(_PIECE, remaining))
            count += len(piece)
            remaining -= len(piece)
        _Storage.uploaded.append(count)
        self.send_response(200)
        self.send_header("content-length", "0")
        self.end_headers()


def _sp_handler(storage_url: str, size: int) -> type[BaseHTTPRequestHandler]:
    class _SpApi(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class names it so
            """Stay silent."""

        def _answer(self, answer: dict[str, object]) -> None:
            body = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            """Answer the token request and createFeedDocument."""
            self.rfile.read(int(self.headers.get("content-length") or 0))
            if self.path == "/auth/o2/token":
                self._answer({"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600})
            else:
                self._answer({"feedDocumentId": "FEED", "url": f"{storage_url}/upload"})

        def do_GET(self) -> None:
            """Answer getReportDocument: DOC is the gzip report, RESUMED and SKIPPED the plain ones."""
            if self.path.endswith("/RESUMED"):
                self._answer({"reportDocumentId": "RESUMED", "url": f"{storage_url}/plain?size={size}&plain=1"})
            elif self.path.endswith("/SKIPPED"):
                self._answer({"reportDocumentId": "SKIPPED", "url": f"{storage_url}/plain?size={size}&plain=1&ignore=1"})
            elif self.path.endswith("/ROWS"):
                self._answer({"reportDocumentId": "ROWS", "url": f"{storage_url}/rows?size={size}&rows=1"})
            else:
                self._answer({"reportDocumentId": "DOC", "url": f"{storage_url}/download?size={size}", "compressionAlgorithm": "GZIP"})

    return _SpApi


class _WorkersEnded:
    """Sends operation calls like the transport it wraps, and returns once their worker threads are gone.

    The library sends each SP-API exchange on a worker thread it never waits for. On a
    free-threaded interpreter a thread holds its own array of reference counts, 256 KiB here,
    until the system ends it, and a busy machine can end it only when the document is already
    flowing. That array belongs to the call, not to the document, so it must not overlap the
    transfer being measured.

    Joining what ``threading.enumerate()`` lists would not do: a thread leaves that list before
    it gives its memory back. The profile hook sees every thread at its start instead.
    """

    def __init__(self, transport: OperationTransport) -> None:
        self._transport = transport
        self._started: list[threading.Thread] = []
        threading.setprofile(self._note)

    def _note(self, *_event: object) -> None:
        sys.setprofile(None)
        self._started.append(threading.current_thread())

    def call(self, request: OperationRequest) -> RawResponse:
        """Send ``request`` through the wrapped transport."""
        answer = self._transport.call(request)
        while self._started:
            self._started.pop().join()
        return answer


def _serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _zeros(size: int) -> Iterator[bytes]:
    for _ in range(size // _PIECE):
        yield bytes(_PIECE)


def _messages(count: int) -> Iterator[MessagesDelete]:
    for index in range(count):
        yield MessagesDelete(message_id=index + 1, sku=f"SKU-{index:08d}")


def _read_rows(reports: ReportDocuments) -> int:
    model = report_model("GET_SALES_AND_TRAFFIC_REPORT")
    with reports.download("ROWS") as content:
        return sum(1 for part in content.rows(model) if part.name == "sales_and_traffic_by_asin")


def _run(url: str) -> tuple[ReportDocuments, FeedDocuments]:
    settings = AmazonSettings.model_validate(
        {
            "client_id": "cid",
            "client_secret": "secret",
            "refresh_token": "Atzr|refresh",
            "region": "EU",
            "token_cache": {"enabled": False},
            "documents": {"backoff_base": 0.001, "backoff_cap": 0.001},
        }
    )
    clock = SystemClock()
    overrides = TransportOverrides(endpoint=url, lwa_url=url + "/auth/o2/token", limiter=RateLimiter(clock=clock))
    transport = _WorkersEnded(create_transport(settings, overrides=overrides))
    transfer = create_document_transfer(settings, overrides=TransportOverrides(endpoint=url))
    policy = create_document_policy(settings)
    reports = ReportsClient(transport)
    # The first call also requests the access token, on a second worker thread; made here, every
    # measured transfer makes exactly one exchange.
    reports.get_report_document(report_document_id="DOC")
    return ReportDocuments(reports=reports, transfer=transfer, policy=policy), FeedDocuments(feeds=FeedsClient(transport), transfer=transfer, policy=policy)


def _rise(work: Callable[[], _T]) -> tuple[_T, int]:
    """Run ``work`` and return its result with how far traced memory rose above where it started.

    The rise, not the peak, is what one transfer costs: the peak also counts what earlier steps
    left alive (pooled connections, buffers, caches), and that level differs between builds - a
    free-threaded interpreter keeps about three times as much live as a regular one - while it
    does not depend on the document.
    """
    tracemalloc.reset_peak()
    start = tracemalloc.get_traced_memory()[0]
    result = work()
    return result, tracemalloc.get_traced_memory()[1] - start


def _serve_all(size: int) -> None:
    """Serve storage and two SP-APIs (1 MiB and ``size``), print their URLs, and serve until stdin closes."""
    storage = _serve(_Storage)
    storage_url = f"http://127.0.0.1:{storage.server_address[1]}"
    urls = {"storage": storage_url}
    for name, document_size in (("warm", _MIB), ("measured", size)):
        urls[name] = f"http://127.0.0.1:{_serve(_sp_handler(storage_url, document_size)).server_address[1]}"
    print(json.dumps(urls), flush=True)
    sys.stdin.read()


def _stats(storage_url: str) -> dict[str, list[int]]:
    with urllib.request.urlopen(f"{storage_url}/stats", timeout=30) as answer:  # noqa: S310 - the probe's own server on 127.0.0.1
        stats: dict[str, list[int]] = json.loads(answer.read())
    return stats


def main() -> None:
    """Measure one download and one upload of the size given in MiB."""
    size = int(os.environ["DOCUMENT_PROBE_MIB"]) * _MIB
    servers = subprocess.Popen(
        [sys.executable, "-m", "document_memory_probe"],
        cwd=Path(__file__).parent,
        env={**os.environ, "DOCUMENT_PROBE_SERVE": str(size)},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        encoding="utf-8",
    )
    try:
        assert servers.stdout is not None
        _measure(size, json.loads(servers.stdout.readline()))
    finally:
        servers.communicate(timeout=30)


def _measure(size: int, urls: dict[str, str]) -> None:
    storage_url = urls["storage"]
    # A first, small round loads every module and code path before measuring starts.
    warm_reports, warm_feeds = _run(urls["warm"])
    for document in ("DOC", "RESUMED", "SKIPPED"):
        sum(len(piece) for piece in warm_reports.chunks(document))
    warm_feeds.upload(_zeros(_MIB), content_type="text/plain", size=_MIB)
    _read_rows(warm_reports)
    warm_feeds.upload_listings_feed(Header(seller_id="A1EXAMPLE"), messages=_messages(_MIB // _BYTES_PER_MESSAGE))

    reports, feeds = _run(urls["measured"])
    tracemalloc.start()
    downloaded, download_peak = _rise(lambda: sum(len(piece) for piece in reports.chunks("DOC")))
    _, upload_peak = _rise(lambda: feeds.upload(_zeros(size), content_type="text/plain", size=size))
    resumed, resumed_peak = _rise(lambda: sum(len(piece) for piece in reports.chunks("RESUMED")))
    skipped, skipped_peak = _rise(lambda: sum(len(piece) for piece in reports.chunks("SKIPPED")))
    rows, rows_peak = _rise(lambda: _read_rows(reports))
    _, feed_peak = _rise(lambda: feeds.upload_listings_feed(Header(seller_id="A1EXAMPLE"), messages=_messages(size // _BYTES_PER_MESSAGE)))
    tracemalloc.stop()
    # The storage server counts in its own process: the measured upload is the one before the feed.
    stats = _stats(storage_url)
    measured = {
        "downloaded": downloaded,
        "uploaded": stats["uploaded"][-2],
        "resumed": resumed,
        "skipped": skipped,
        "download_peak": download_peak,
        "upload_peak": upload_peak,
        "resumed_peak": resumed_peak,
        "skipped_peak": skipped_peak,
        "rows_written": stats["rows"][-1],
        "rows_read": rows,
        "rows_peak": rows_peak,
        "feed_uploaded": stats["uploaded"][-1],
        "feed_peak": feed_peak,
    }
    print(json.dumps({**measured, "library": lib_amazon_api.__file__}))


if __name__ == "__main__":
    if "DOCUMENT_PROBE_SERVE" in os.environ:
        _serve_all(int(os.environ["DOCUMENT_PROBE_SERVE"]))
    else:
        main()
