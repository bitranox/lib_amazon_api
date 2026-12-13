"""Feed and report document content over HTTP, streamed in both directions.

Implements :class:`~lib_amazon_api.application.ports.DocumentTransfer`. A presigned URL points
at Amazon's storage service, not at an SP-API host, and carries its own authorization, so no
SP-API header is sent to it. The content passes through in pieces and is never held whole.

The timeout bounds each socket operation (connect, every read, every write), not the whole
transfer: a large report may take longer than any fixed budget, while a peer that stops
answering is still cut off.

A download can start at a byte other than the first (``start``), which is how
:mod:`lib_amazon_api.documents` continues one that failed: it asks with ``Range: bytes=<start>-``.
A 206 answer whose ``Content-Range`` begins at that byte is read as it is; a 200 answer (a
server that ignores the header) is the whole document again, and its first ``start`` bytes are
dropped. The transfer does not retry anything itself; it carries the retry settings
(:class:`DocumentRetry`) that the document helpers apply, and the byte limits
(:class:`~lib_amazon_api.domain.documents.DocumentLimits`) of the typed parse they offer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2

from ..application.ports import DOCUMENT_PIECE_SIZE
from ..domain.documents import DocumentLimits
from ..domain.errors import DocumentError, NetworkError, RequestTimeoutError
from .clock import SystemClock
from .deadline import validate_timeout
from .sp_api_transport import RetryPolicy
from .urls import HTTPS_OR_LOOPBACK_RULE, is_https_or_loopback

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from typing import Self

    from ..application.ports import Clock

__all__ = ["DocumentRetry", "HttpxDocumentTransfer"]

_OPERATION_UPLOAD = "document-upload"
_OPERATION_DOWNLOAD = "document-download"
_HTTP_SUCCESS_RANGE = range(200, 300)
# The first byte position of a Content-Range answer: "bytes 1000-1999/2000" or "bytes 1000-1999/*".
_RANGE_START = re.compile(r"bytes ([0-9]+)-")


@dataclass(frozen=True, slots=True)
class DocumentRetry:
    """How the document helpers retry a transfer: ``[amazon.documents]`` and the clock they wait on.

    Attributes:
        policy: The number of retries and the backoff between them.
        clock: Measures a URL's age and sleeps the backoff; tests pass a fake one.
    """

    policy: RetryPolicy = field(default_factory=RetryPolicy)
    clock: Clock = field(default_factory=SystemClock)


def _checked(url: str) -> str:
    if not is_https_or_loopback(url):
        raise DocumentError(f"a document URL {HTTPS_OR_LOOPBACK_RULE}")
    return url


def _refusal(response: httpx2.Response, *, what: str) -> DocumentError:
    # The storage service answers in XML; only the status goes into the message, so the
    # presigned URL's signature never reaches a log.
    return DocumentError(f"the storage service answered the {what} with HTTP {response.status_code}", status=response.status_code)


def _bytes_to_drop(response: httpx2.Response, start: int) -> int:
    """Return how many leading bytes of ``response`` lie before ``start``: 0 for a matching 206, ``start`` for a 200.

    Raises:
        DocumentError: A 206 whose ``Content-Range`` does not begin at ``start``.
    """
    if not start:
        return 0
    if response.status_code != HTTPStatus.PARTIAL_CONTENT:
        return start
    found = _RANGE_START.match(response.headers.get("content-range", ""))
    if found is None or int(found.group(1)) != start:
        raise DocumentError(f"the storage service answered a download from byte {start} with another range", status=response.status_code)
    return 0


def _after(pieces: Iterator[bytes], drop: int, *, start: int) -> Iterator[bytes]:
    """Yield ``pieces`` without their first ``drop`` bytes.

    Raises:
        DocumentError: The content ends before ``start`` (a document shorter than what was already read).
    """
    for piece in pieces:
        if drop >= len(piece):
            drop -= len(piece)
            continue
        yield piece[drop:] if drop else piece
        drop = 0
    if drop:
        raise DocumentError(f"the storage service answered a download from byte {start} with a shorter document")


class HttpxDocumentTransfer:
    """Uploads and downloads document content through one pooled httpx2 client.

    Attributes:
        timeout: Seconds each socket operation may take.
        retry: The retry settings the document helpers apply to transfers through it.
        limits: The byte limits of a typed parse of content downloaded through it
            (``ReportContent.parse`` and ``ReportContent.rows``).
    """

    def __init__(
        self, *, timeout: float, client: httpx2.Client | None = None, retry: DocumentRetry | None = None, limits: DocumentLimits | None = None
    ) -> None:
        """Create the transfer.

        Args:
            timeout: Seconds each socket operation may take.
            client: The httpx2 client to use; by default one with that timeout and no redirects.
            retry: The retry settings the document helpers apply; by default
                :class:`DocumentRetry`'s (4 retries, the system clock).
            limits: The byte limits of a typed parse; by default :class:`DocumentLimits`'s
                (32 MiB for a whole document, 1 MiB for a row).

        Raises:
            TypeError: ``timeout`` is not a number.
            ValueError: ``timeout`` is not a finite positive number of at most 2147483 seconds.
        """
        self.timeout = validate_timeout(timeout)
        self.retry = retry if retry is not None else DocumentRetry()
        self.limits = limits if limits is not None else DocumentLimits()
        self._client = client if client is not None else httpx2.Client(timeout=self.timeout, follow_redirects=False)

    def __enter__(self) -> Self:
        """Return the transfer itself; leaving the block closes it."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close the transfer."""
        self.close()

    def close(self) -> None:
        """Close the pooled connections."""
        self._client.close()

    def upload(self, url: str, *, content_type: str, chunks: Iterable[bytes], size: int) -> None:
        """PUT ``size`` bytes from ``chunks`` to the presigned ``url``.

        Args:
            url: The presigned URL.
            content_type: The ``content-type`` the URL was created for.
            chunks: The content; together exactly ``size`` bytes.
            size: The content length; sent as ``content-length``, since the storage service
                refuses a chunked body.

        Raises:
            DocumentError: The URL is not allowed, or the storage service refused the upload.
            RequestTimeoutError: A socket operation took longer than the timeout.
            NetworkError: The connection failed, or ``chunks`` held more or fewer than ``size`` bytes.
        """
        headers = {"content-type": content_type, "content-length": str(size)}
        try:
            response = self._client.put(_checked(url), content=chunks, headers=headers)
        except httpx2.TimeoutException:
            raise RequestTimeoutError(operation=_OPERATION_UPLOAD, timeout=self.timeout) from None
        except httpx2.TransportError as exc:
            raise NetworkError(operation=_OPERATION_UPLOAD, reason=type(exc).__name__) from None
        if response.status_code not in _HTTP_SUCCESS_RANGE:
            raise _refusal(response, what="upload")

    def download(self, url: str, *, start: int = 0, on_content_type: Callable[[str | None], None] | None = None) -> Iterator[bytes]:
        """GET the presigned ``url`` and yield its bytes as stored, from byte ``start`` on, piece by piece.

        The bytes are the raw body: a ``content-encoding`` the storage service sets is not
        undone here, because the document's own ``compressionAlgorithm`` already says how to
        decode it.

        Args:
            url: The presigned URL.
            start: The first byte to yield. Above 0 the request asks for ``Range: bytes=<start>-``;
                a 206 answer must begin at that byte, and a 200 answer is read from its
                beginning with the first ``start`` bytes dropped.
            on_content_type: Called with the answer's ``content-type`` header (None when it has
                none) once the status is a success, before the first piece.

        Yields:
            Pieces of at most 64 KiB.

        Raises:
            DocumentError: The URL is not allowed, the storage service refused the download,
                answered a range that begins elsewhere, or sent fewer than ``start`` bytes.
            RequestTimeoutError: A socket operation took longer than the timeout.
            NetworkError: The connection failed.
        """
        headers = {"range": f"bytes={start}-"} if start else {}
        try:
            with self._client.stream("GET", _checked(url), headers=headers) as response:
                if response.status_code not in _HTTP_SUCCESS_RANGE:
                    raise _refusal(response, what="download")
                drop = _bytes_to_drop(response, start)
                if on_content_type is not None:
                    on_content_type(response.headers.get("content-type"))
                yield from _after(response.iter_raw(DOCUMENT_PIECE_SIZE), drop, start=start)
        except httpx2.TimeoutException:
            raise RequestTimeoutError(operation=_OPERATION_DOWNLOAD, timeout=self.timeout) from None
        except httpx2.TransportError as exc:
            raise NetworkError(operation=_OPERATION_DOWNLOAD, reason=type(exc).__name__) from None
