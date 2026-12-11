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

        transfer = create_document_transfer(settings)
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
from typing import IO, TYPE_CHECKING

from .apis.feeds_2021_06_30.models import CreateFeedDocumentSpecification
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

_PIECE_SIZE = 64 * 1024
# wbits 16 + MAX_WBITS: a gzip header and trailer around the deflate stream.
_GZIP_WBITS = 16 + zlib.MAX_WBITS
_GZIP = "GZIP"


def gunzip_chunks(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Decompress gzip content piece by piece; memory stays flat whatever the expansion.

    Each decompression step is capped at 64 KiB of output, the rest of the input waits in
    ``unconsumed_tail``. A file of several gzip members (concatenated archives) is read
    member after member, as ``gunzip`` does.

    Args:
        chunks: The compressed content.

    Yields:
        Decompressed pieces of at most 64 KiB.

    Raises:
        DocumentError: The content is not gzip, is damaged, or ends inside a member.

    Examples:
        >>> import gzip
        >>> b"".join(gunzip_chunks([gzip.compress(b"a\\tb\\n")[:9], gzip.compress(b"a\\tb\\n")[9:]]))
        b'a\\tb\\n'
    """
    inflater = zlib.decompressobj(_GZIP_WBITS)
    fed = False
    try:
        for chunk in chunks:
            pending = chunk
            while pending:
                fed = True
                piece = inflater.decompress(pending, _PIECE_SIZE)
                if piece:
                    yield piece
                if inflater.eof:
                    pending = inflater.unused_data
                    inflater, fed = zlib.decompressobj(_GZIP_WBITS), False
                else:
                    pending = inflater.unconsumed_tail
    except zlib.error as exc:
        raise DocumentError(f"the document is not valid gzip: {exc}") from None
    if fed and not inflater.eof:
        raise DocumentError("the document ends inside its gzip content: it was cut short")


def _decoded(chunks: Iterable[bytes], compression: object, *, what: str) -> Iterator[bytes]:
    # compression is the model's open enum: the member or, for a value added later, a str.
    # Both compare equal to their text, and an unknown one is refused rather than passed on raw.
    if compression is None:
        return iter(chunks)
    if compression == _GZIP:
        return gunzip_chunks(chunks)
    raise DocumentError(f"the {what} is compressed with {compression!s}, which is not supported")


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
    while piece := stream.read(_PIECE_SIZE):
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
        if not document.url:
            raise DocumentError("getReportDocument answered without a url")
        yield from _decoded(self._transfer.download(document.url), document.compression_algorithm, what="report document")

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
        if not document.url:
            raise DocumentError("getFeedDocument answered without a url")
        yield from _decoded(self._transfer.download(document.url), document.compression_algorithm, what="feed document")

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
