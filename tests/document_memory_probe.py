"""Run in a fresh interpreter by test_documents: peak memory of one download and one upload.

Usage: ``DOCUMENT_PROBE_MIB=<MiB> python -m document_memory_probe``. Starts its own SP-API and storage servers on
127.0.0.1; the storage server makes the gzip report on the fly and reads an upload in pieces,
so the servers hold no document either. Prints one JSON object: the decompressed bytes
downloaded, the bytes uploaded, the peak traced memory of each direction, and the file the
library was imported from (so the caller can tell it measured the tree under test).
"""

from __future__ import annotations

import json
import os
import threading
import tracemalloc
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, ClassVar

import lib_amazon_api
from lib_amazon_api.adapters.clock import SystemClock
from lib_amazon_api.adapters.rate_limiter import RateLimiter
from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import TransportOverrides, create_document_transfer, create_transport
from lib_amazon_api.config import AmazonSettings
from lib_amazon_api.documents import FeedDocuments, ReportDocuments

if TYPE_CHECKING:
    from collections.abc import Iterator

_PIECE = 64 * 1024
_MIB = 1024 * 1024


class _Storage(BaseHTTPRequestHandler):
    uploaded: ClassVar[list[int]] = []

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class names it so
        """Stay silent."""

    def do_GET(self) -> None:
        """Send ``size`` zero bytes as gzip, made piece by piece; the connection end marks the end."""
        size = int(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)["size"][0])
        self.send_response(200)
        self.end_headers()
        deflater = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
        for _ in range(size // _PIECE):
            self.wfile.write(deflater.compress(bytes(_PIECE)))
        self.wfile.write(deflater.flush())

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
            """Answer getReportDocument."""
            self._answer({"reportDocumentId": "DOC", "url": f"{storage_url}/download?size={size}", "compressionAlgorithm": "GZIP"})

    return _SpApi


def _serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _zeros(size: int) -> Iterator[bytes]:
    for _ in range(size // _PIECE):
        yield bytes(_PIECE)


def _run(size: int, storage_url: str) -> tuple[ReportDocuments, FeedDocuments]:
    sp = _serve(_sp_handler(storage_url, size))
    url = f"http://127.0.0.1:{sp.server_address[1]}"
    settings = AmazonSettings.model_validate(
        {"client_id": "cid", "client_secret": "secret", "refresh_token": "Atzr|refresh", "region": "EU", "token_cache": {"enabled": False}}
    )
    clock = SystemClock()
    transport = create_transport(settings, overrides=TransportOverrides(endpoint=url, lwa_url=url + "/auth/o2/token", limiter=RateLimiter(clock=clock)))
    transfer = create_document_transfer(settings)
    return ReportDocuments(reports=ReportsClient(transport), transfer=transfer), FeedDocuments(feeds=FeedsClient(transport), transfer=transfer)


def main() -> None:
    """Measure one download and one upload of the size given in MiB."""
    size = int(os.environ["DOCUMENT_PROBE_MIB"]) * _MIB
    storage = _serve(_Storage)
    storage_url = f"http://127.0.0.1:{storage.server_address[1]}"
    # A first, small round loads every module and code path before measuring starts.
    warm_reports, warm_feeds = _run(_MIB, storage_url)
    sum(len(piece) for piece in warm_reports.chunks("DOC"))
    warm_feeds.upload(_zeros(_MIB), content_type="text/plain", size=_MIB)

    reports, feeds = _run(size, storage_url)
    tracemalloc.start()
    downloaded = sum(len(piece) for piece in reports.chunks("DOC"))
    download_peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.reset_peak()
    feeds.upload(_zeros(size), content_type="text/plain", size=size)
    upload_peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    measured = {"downloaded": downloaded, "uploaded": _Storage.uploaded[-1], "download_peak": download_peak, "upload_peak": upload_peak}
    print(json.dumps({**measured, "library": lib_amazon_api.__file__}))


if __name__ == "__main__":
    main()
