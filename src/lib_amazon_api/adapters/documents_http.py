"""Feed and report document content over HTTP, streamed in both directions.

Implements :class:`~lib_amazon_api.application.ports.DocumentTransfer`. A presigned URL points
at Amazon's storage service, not at an SP-API host, and carries its own authorization, so no
SP-API header is sent to it. The content passes through in pieces and is never held whole.

The timeout bounds each socket operation (connect, every read, every write), not the whole
transfer: a large report may take longer than any fixed budget, while a peer that stops
answering is still cut off.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx2

from ..application.ports import DOCUMENT_PIECE_SIZE
from ..domain.errors import DocumentError, NetworkError, RequestTimeoutError
from .deadline import validate_timeout
from .urls import HTTPS_OR_LOOPBACK_RULE, is_https_or_loopback

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from typing import Self

__all__ = ["HttpxDocumentTransfer"]

_OPERATION_UPLOAD = "document-upload"
_OPERATION_DOWNLOAD = "document-download"
_HTTP_SUCCESS_RANGE = range(200, 300)


def _checked(url: str) -> str:
    if not is_https_or_loopback(url):
        raise DocumentError(f"a document URL {HTTPS_OR_LOOPBACK_RULE}")
    return url


def _refusal(response: httpx2.Response, *, what: str) -> DocumentError:
    # The storage service answers in XML; only the status goes into the message, so the
    # presigned URL's signature never reaches a log.
    return DocumentError(f"the storage service answered the {what} with HTTP {response.status_code}", status=response.status_code)


class HttpxDocumentTransfer:
    """Uploads and downloads document content through one pooled httpx2 client."""

    def __init__(self, *, timeout: float, client: httpx2.Client | None = None) -> None:
        """Create the transfer.

        Args:
            timeout: Seconds each socket operation may take.
            client: The httpx2 client to use; by default one with that timeout and no redirects.

        Raises:
            TypeError: ``timeout`` is not a number.
            ValueError: ``timeout`` is not a finite positive number of at most 2147483 seconds.
        """
        self.timeout = validate_timeout(timeout)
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

    def download(self, url: str) -> Iterator[bytes]:
        """GET the presigned ``url`` and yield its bytes as stored, piece by piece.

        The bytes are the raw body: a ``content-encoding`` the storage service sets is not
        undone here, because the document's own ``compressionAlgorithm`` already says how to
        decode it.

        Args:
            url: The presigned URL.

        Yields:
            Pieces of at most 64 KiB.

        Raises:
            DocumentError: The URL is not allowed, or the storage service refused the download.
            RequestTimeoutError: A socket operation took longer than the timeout.
            NetworkError: The connection failed.
        """
        try:
            with self._client.stream("GET", _checked(url)) as response:
                if response.status_code not in _HTTP_SUCCESS_RANGE:
                    raise _refusal(response, what="download")
                yield from response.iter_raw(DOCUMENT_PIECE_SIZE)
        except httpx2.TimeoutException:
            raise RequestTimeoutError(operation=_OPERATION_DOWNLOAD, timeout=self.timeout) from None
        except httpx2.TransportError as exc:
            raise NetworkError(operation=_OPERATION_DOWNLOAD, reason=type(exc).__name__) from None
