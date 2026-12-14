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
dropped. The transfer does not retry anything itself: the document helpers do, as their
:class:`~lib_amazon_api.documents.DocumentPolicy` says.
"""

from __future__ import annotations

import re
import urllib.parse
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2

from ..application.ports import DOCUMENT_PIECE_SIZE
from ..domain.errors import DocumentError
from .deadline import validate_timeout
from .http import pooled_client, request_failure
from .urls import HTTPS_OR_LOOPBACK_RULE, is_https_or_loopback

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from typing import Self

__all__ = ["HttpxDocumentTransfer"]

_OPERATION_UPLOAD = "document-upload"
_OPERATION_DOWNLOAD = "document-download"
_HTTP_SUCCESS_RANGE = range(200, 300)
# The first byte position of a Content-Range answer: "bytes 1000-1999/2000" or "bytes 1000-1999/*".
# At most 20 digits, as many as a 64-bit byte offset has: a longer number is no offset, and int()
# would refuse one over 4300 digits with a ValueError instead of the DocumentError below.
_RANGE_START = re.compile(r"bytes ([0-9]{1,20})-")


def _checked(url: str, *, loopback: bool) -> str:
    """Return ``url`` when a transfer may go there.

    Raises:
        DocumentError: ``url`` is not https, and plain http to a loopback host is not allowed
            or ``url`` names another host.
    """
    if loopback:
        if not is_https_or_loopback(url):
            raise DocumentError(f"a document URL {HTTPS_OR_LOOPBACK_RULE}")
        return url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise DocumentError("a document URL must be an https URL")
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

    A presigned URL comes from Amazon's answer, so it is trusted only as far as the endpoint
    that answered: plain http to a loopback host is allowed only when the SP-API endpoint is
    itself on this machine (``loopback``), as in tests; otherwise every URL must be https.

    Attributes:
        timeout: Seconds each socket operation may take.
        loopback: Whether plain http to a loopback host is allowed.
    """

    def __init__(self, *, timeout: float, loopback: bool, client: httpx2.Client | None = None) -> None:
        """Create the transfer.

        Args:
            timeout: Seconds each socket operation may take.
            loopback: Allow plain http to a loopback host; only for an SP-API endpoint that is
                itself an http loopback URL.
            client: The httpx2 client to use; by default one with that timeout and no redirects.

        Raises:
            TypeError: ``timeout`` is not a number.
            ValueError: ``timeout`` is not a finite positive number of at most 2147483 seconds.
        """
        self.timeout = validate_timeout(timeout)
        self.loopback = loopback
        self._client = pooled_client(timeout=self.timeout, client=client)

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
            NetworkError: The connection failed, the answer's content-encoding did not decode,
                or ``chunks`` held more or fewer than ``size`` bytes.
        """
        headers = {"content-type": content_type, "content-length": str(size)}
        try:
            response = self._client.put(_checked(url, loopback=self.loopback), content=chunks, headers=headers)
        except httpx2.RequestError as exc:
            # A timeout, a TransportError, or a DecodingError: the answer's content-encoding did not decode.
            raise request_failure(exc, operation=_OPERATION_UPLOAD, timeout=self.timeout) from None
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
            with self._client.stream("GET", _checked(url, loopback=self.loopback), headers=headers) as response:
                if response.status_code not in _HTTP_SUCCESS_RANGE:
                    raise _refusal(response, what="download")
                drop = _bytes_to_drop(response, start)
                if on_content_type is not None:
                    on_content_type(response.headers.get("content-type"))
                yield from _after(response.iter_raw(DOCUMENT_PIECE_SIZE), drop, start=start)
        except httpx2.RequestError as exc:
            raise request_failure(exc, operation=_OPERATION_DOWNLOAD, timeout=self.timeout) from None
