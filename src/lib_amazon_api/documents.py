"""Feed and report documents, streamed: never held whole in memory.

A feed's content is uploaded, and a report's or a feed result's content downloaded, through a
presigned URL the Feeds or Reports API hands out (described in their models). These helpers
ask the generated client for that URL and move the content piece by piece through a
:class:`~lib_amazon_api.application.ports.DocumentTransfer`:

- :class:`FeedDocuments`: ``createFeedDocument`` then a PUT of a file or of an iterable of
  bytes; ``getFeedDocument`` then a download of the processing report.
- :class:`ReportDocuments`: ``getReportDocument`` then a download.

A downloaded document whose ``compressionAlgorithm`` is ``GZIP`` is decompressed on the way,
with a bounded output per step, so a small compressed document that expands to gigabytes still
passes in 64 KiB pieces.

Examples:
    Download a report to a file and upload a feed (``transport`` from
    :func:`lib_amazon_api.composition.create_transport`)::

        from lib_amazon_api.composition import create_document_transfer

        with create_document_transfer(settings) as transfer:
            reports = ReportDocuments(reports=ReportsClient(transport), transfer=transfer)
            reports.save("amzn1.spdoc.1.4.na.example", Path("/tmp/report.tsv"))
            feeds = FeedDocuments(feeds=FeedsClient(transport), transfer=transfer)
            document_id = feeds.upload(Path("/tmp/feed.json"), content_type="application/json; charset=UTF-8")
"""

from __future__ import annotations

import os
import tempfile
import zlib
from pathlib import Path
from typing import IO, TYPE_CHECKING, Protocol

from .apis.feeds_2021_06_30.models import CreateFeedDocumentSpecification, FeedDocumentCompressionAlgorithm
from .apis.reports_2021_06_30.models import ReportDocumentCompressionAlgorithm
from .application.ports import DOCUMENT_PIECE_SIZE
from .domain.errors import DocumentError

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from .apis.feeds_2021_06_30 import FeedsClient
    from .apis.reports_2021_06_30 import ReportsClient
    from .application.ports import DocumentTransfer

__all__ = [
    "FeedDocuments",
    "ReportDocuments",
    "gunzip_chunks",
]

# wbits 16 + MAX_WBITS: a gzip header and trailer around the deflate stream.
_GZIP_WBITS = 16 + zlib.MAX_WBITS
_GZIP = frozenset({ReportDocumentCompressionAlgorithm.GZIP, FeedDocumentCompressionAlgorithm.GZIP})
#: A document's compression as its model declares it: the member, or a value added later as text.
_Compression = ReportDocumentCompressionAlgorithm | FeedDocumentCompressionAlgorithm | str | None


class _Downloadable(Protocol):
    """A getReportDocument or getFeedDocument answer: where the content is, and how it is compressed."""

    @property
    def url(self) -> str | None:
        """The presigned URL."""
        ...

    @property
    def compression_algorithm(self) -> _Compression:
        """The compression, or None for plain content."""
        ...


class _GzipStream:
    """The inflater of the current gzip member, and what has been read so far."""

    def __init__(self) -> None:
        self._inflater = zlib.decompressobj(_GZIP_WBITS)
        self._started = False
        self._members = 0

    def feed(self, window: memoryview) -> Iterator[bytes]:
        """Decompress one window of input (at most 64 KiB), in steps of at most 64 KiB of output."""
        pending: bytes | memoryview = window
        while pending:
            self._started = True
            piece = self._inflater.decompress(pending, DOCUMENT_PIECE_SIZE)
            if piece:
                yield piece
            if self._inflater.eof:
                pending = self._inflater.unused_data
                self._inflater, self._started = zlib.decompressobj(_GZIP_WBITS), False
                self._members += 1
            else:
                pending = self._inflater.unconsumed_tail

    def finish(self) -> None:
        """Refuse content that ended inside a member, or held no member at all."""
        if self._started:
            raise DocumentError("the document ends inside its gzip content: it was cut short")
        if not self._members:
            raise DocumentError("the document is declared GZIP but is empty: gzip content is never zero bytes")


def gunzip_chunks(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Decompress gzip content piece by piece; memory stays flat whatever the expansion.

    Each input piece is fed in windows of at most 64 KiB and each decompression step is capped
    at 64 KiB of output, so neither memory nor time grows faster than the content, however
    large the pieces handed in. A file of several gzip members (concatenated archives) is read
    member after member, as ``gunzip`` does.

    Args:
        chunks: The compressed content.

    Yields:
        Decompressed pieces of at most 64 KiB.

    Raises:
        DocumentError: The content is not gzip, is damaged, ends inside a member, or is empty.

    Examples:
        >>> import gzip
        >>> b"".join(gunzip_chunks([gzip.compress(b"a\\tb\\n")[:9], gzip.compress(b"a\\tb\\n")[9:]]))
        b'a\\tb\\n'
    """
    stream = _GzipStream()
    try:
        for chunk in chunks:
            # A window, not the whole piece: unconsumed_tail is a fresh copy of what is left, so
            # the copies of one huge piece would add up to the square of its size.
            view = memoryview(chunk)
            for start in range(0, len(view), DOCUMENT_PIECE_SIZE):
                yield from stream.feed(view[start : start + DOCUMENT_PIECE_SIZE])
    except zlib.error as exc:
        raise DocumentError(f"the document is not valid gzip: {exc}") from None
    stream.finish()


def _decoded(chunks: Iterable[bytes], compression: _Compression, *, what: str) -> Iterator[bytes]:
    # A value Amazon added after the model was generated arrives as text; it is refused rather
    # than passed on raw.
    if compression is None:
        return iter(chunks)
    if compression in _GZIP:
        return gunzip_chunks(chunks)
    raise DocumentError(f"the {what} is compressed with {compression!s}, which is not supported")


def _document_content(document: _Downloadable, *, transfer: DocumentTransfer, operation: str, what: str) -> Iterator[bytes]:
    """Download what ``document`` points at and decompress it; refuse an answer without a URL."""
    if not document.url:
        raise DocumentError(f"{operation} answered without a url")
    return _decoded(transfer.download(document.url), document.compression_algorithm, what=what)


def _write(chunks: Iterable[bytes], target: Path) -> int:
    """Write ``chunks`` to ``target`` through a temporary file beside it; return the byte count.

    The temporary file gets a fresh random name and is created exclusively (never through a link
    someone planted). On POSIX it is mode 0600, readable by its owner only, as a report can carry
    personal data; the replaced target takes that mode. On Windows the mode sets no access list:
    the file takes its folder's, on every Python release.
    Two saves of one target never mix their bytes; on Windows, a save whose replace meets
    another save's replace of the same target raises ``PermissionError`` and leaves the other's
    complete file in place.
    """
    # mkstemp: O_CREAT | O_EXCL (O_NOFOLLOW where the OS has it), mode 0600, a random name;
    # each save, also of one target from two threads, writes its own file.
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".part")
    partial = Path(name)
    written = 0
    try:
        with os.fdopen(handle, "wb") as out:
            for chunk in chunks:
                out.write(chunk)
                written += len(chunk)
        partial.replace(target)
    finally:
        # A failure leaves the previous target untouched and no partial file behind.
        partial.unlink(missing_ok=True)
    return written


def _file_chunks(stream: IO[bytes]) -> Iterator[bytes]:
    while piece := stream.read(DOCUMENT_PIECE_SIZE):
        yield piece


class ReportDocuments:
    """Downloads report documents through their presigned URL."""

    def __init__(self, *, reports: ReportsClient, transfer: DocumentTransfer) -> None:
        """Create the helper.

        Args:
            reports: The Reports API client (2021-06-30).
            transfer: Moves the content; build one with
                :func:`lib_amazon_api.composition.create_document_transfer`.
        """
        self._reports = reports
        self._transfer = transfer

    def chunks(self, report_document_id: str) -> Iterator[bytes]:
        """Yield the report's content, decompressed, piece by piece.

        Args:
            report_document_id: The id ``getReport`` returned as ``reportDocumentId``.

        Yields:
            Pieces of the content (at most 64 KiB each).

        Raises:
            DocumentError: No URL in the answer, an unknown compression, damaged content, or
                the storage service refused.
            lib_amazon_api.domain.errors.AmazonApiError: The ``getReportDocument`` call failed.
        """
        document = self._reports.get_report_document(report_document_id=report_document_id)
        yield from _document_content(document, transfer=self._transfer, operation="getReportDocument", what="report document")

    def save(self, report_document_id: str, target: Path) -> int:
        """Write the report's content, decompressed, to ``target``.

        The content goes to a temporary file beside ``target`` first and replaces it only when
        complete, so a failed download leaves an existing file as it was. On POSIX the saved file
        is mode 0600, readable by its owner only, also when it replaces a file with another mode;
        on Windows it takes its folder's access list.

        Args:
            report_document_id: The id ``getReport`` returned as ``reportDocumentId``.
            target: The file to write.

        Returns:
            The number of bytes written.

        Raises:
            DocumentError: See :meth:`chunks`.
            OSError: ``target`` cannot be written.
        """
        return _write(self.chunks(report_document_id), target)


class FeedDocuments:
    """Uploads feed content and downloads feed processing reports through presigned URLs."""

    def __init__(self, *, feeds: FeedsClient, transfer: DocumentTransfer) -> None:
        """Create the helper.

        Args:
            feeds: The Feeds API client (2021-06-30).
            transfer: Moves the content; build one with
                :func:`lib_amazon_api.composition.create_document_transfer`.
        """
        self._feeds = feeds
        self._transfer = transfer

    def upload(self, source: Path | bytes | Iterable[bytes], *, content_type: str, size: int | None = None) -> str:
        """Create a feed document and upload its content.

        Args:
            source: A file, the content itself, or the content as an iterable of bytes.
            content_type: The feed's content type, for example
                ``text/tab-separated-values; charset=UTF-8``; the upload is sent with it.
            size: The total length of an iterable ``source``. Without it the content is spooled
                to a temporary file first, because the storage service needs the length before
                the body. Ignored for a file or bytes.

        Returns:
            The ``feedDocumentId`` to pass to ``createFeed`` as ``inputFeedDocumentId``.

        Raises:
            DocumentError: No id or URL in the answer, or the storage service refused.
            lib_amazon_api.domain.errors.AmazonApiError: The ``createFeedDocument`` call failed.
            OSError: ``source`` cannot be read.
        """
        created = self._feeds.create_feed_document(body=CreateFeedDocumentSpecification(content_type=content_type))
        if not created.feed_document_id or not created.url:
            raise DocumentError("createFeedDocument answered without a feedDocumentId and url")
        if isinstance(source, Path):
            with source.open("rb") as stream:
                self._transfer.upload(created.url, content_type=content_type, chunks=_file_chunks(stream), size=os.fstat(stream.fileno()).st_size)
        elif isinstance(source, bytes):
            self._transfer.upload(created.url, content_type=content_type, chunks=(source,), size=len(source))
        elif size is not None:
            self._transfer.upload(created.url, content_type=content_type, chunks=source, size=size)
        else:
            with tempfile.TemporaryFile() as spool:
                for chunk in source:
                    spool.write(chunk)
                length = spool.tell()
                spool.seek(0)
                self._transfer.upload(created.url, content_type=content_type, chunks=_file_chunks(spool), size=length)
        return created.feed_document_id

    def result_chunks(self, feed_document_id: str) -> Iterator[bytes]:
        """Yield a feed document's content (a processing report), decompressed, piece by piece.

        Args:
            feed_document_id: The id ``getFeed`` returned as ``resultFeedDocumentId``.

        Yields:
            Pieces of the content (at most 64 KiB each).

        Raises:
            DocumentError: No URL in the answer, an unknown compression, damaged content, or
                the storage service refused.
            lib_amazon_api.domain.errors.AmazonApiError: The ``getFeedDocument`` call failed.
        """
        document = self._feeds.get_feed_document(feed_document_id=feed_document_id)
        yield from _document_content(document, transfer=self._transfer, operation="getFeedDocument", what="feed document")

    def save_result(self, feed_document_id: str, target: Path) -> int:
        """Write a feed document's content, decompressed, to ``target`` (as :meth:`ReportDocuments.save`).

        Args:
            feed_document_id: The id ``getFeed`` returned as ``resultFeedDocumentId``.
            target: The file to write.

        Returns:
            The number of bytes written.

        Raises:
            DocumentError: See :meth:`result_chunks`.
            OSError: ``target`` cannot be written.
        """
        return _write(self.result_chunks(feed_document_id), target)
