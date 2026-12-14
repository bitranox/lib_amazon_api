"""Feed and report documents, streamed: never held whole in memory.

A feed's content is uploaded, and a report's or a feed result's content downloaded, through a
presigned URL the Feeds or Reports API hands out (described in their models). These helpers
ask the generated client for that URL and move the content piece by piece through a
:class:`~lib_amazon_api.application.ports.DocumentTransfer`:

- :class:`FeedDocuments`: ``createFeedDocument`` then a PUT of a file or of an iterable of
  bytes; ``getFeedDocument`` then a download of the processing report.
- :class:`ReportDocuments`: ``getReportDocument`` then a download; :meth:`ReportDocuments.download`
  also hands out the ``content-type`` and charset the storage service answered with
  (:class:`ReportContent`).

A downloaded document whose ``compressionAlgorithm`` is ``GZIP`` is decompressed on the way,
with a bounded output per step, so a small compressed document that expands to gigabytes still
passes in 64 KiB pieces. The content stays bytes: it is never decoded to text here, since only
the storage service's answer names a charset, and not always.

A transfer that fails with HTTP 500, 502, 503 or 504, a dropped connection or a socket timeout
is retried as the helper's :class:`DocumentPolicy` says (``[amazon.documents]``: a number of
retries in all, with a backoff between them):

- A download continues from the next byte it has not received (``Range: bytes=<n>-``); a
  storage service that ignores the range sends the document again and its first ``n`` bytes are
  dropped. The retry happens below the gzip decompression, which goes on with the same state,
  and below :class:`ReportContent`, so a caller iterating the content sees no break. A presigned
  URL expires after 5 minutes (Amazon's models): one younger than :data:`URL_REUSE_SECONDS` is
  used again, an older one is replaced by a fresh one from ``getReportDocument`` or
  ``getFeedDocument``. A 403 answer gets a fresh URL once, without a backoff; a second 403 is
  raised.
- An upload is sent again whole, to the same URL, while that URL is younger than
  :data:`URL_REUSE_SECONDS`; a second ``createFeedDocument`` is never made. When no retry is
  left, the URL is too old, or the content cannot be read again (an iterable given with
  ``size=``), :meth:`FeedDocuments.upload` raises a :class:`DocumentError` naming the feed
  document, and the caller may call it again.

Any other failure (another 4xx, damaged content) is raised at once.

A JSON report reads into its typed model (:mod:`lib_amazon_api.schemas`) with
:meth:`ReportContent.parse` (whole, up to ``[amazon.documents] max_document_bytes``) or
:meth:`ReportContent.rows` (row by row, memory flat); a feed processing report with
:func:`~lib_amazon_api.schemas.parse_document` or :func:`~lib_amazon_api.schemas.iter_rows` over
:meth:`FeedDocuments.result_chunks`. :meth:`FeedDocuments.upload_listings_feed` uploads a
``JSON_LISTINGS_FEED`` built from its models.

Examples:
    Download a report to a file and upload a feed (``transport`` from
    :func:`lib_amazon_api.composition.create_transport`)::

        from lib_amazon_api.composition import create_document_policy, create_document_transfer

        policy = create_document_policy(settings)
        with create_document_transfer(settings) as transfer:
            reports = ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=policy)
            reports.save("amzn1.spdoc.1.4.na.example", Path("/tmp/report.tsv"))
            with reports.download("amzn1.spdoc.1.4.na.example") as content:
                charset = content.charset  # "UTF-8", or None when the answer names none
                content.save(Path("/tmp/report.tsv"))
            feeds = FeedDocuments(feeds=FeedsClient(transport), transfer=transfer, policy=policy)
            document_id = feeds.upload(Path("/tmp/feed.json"), content_type="application/json; charset=UTF-8")
"""

from __future__ import annotations

import os
import tempfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from email.message import Message
from email.utils import collapse_rfc2231_value
from functools import partial
from http import HTTPStatus
from itertools import chain
from pathlib import Path
from typing import IO, TYPE_CHECKING, Protocol, runtime_checkable

from .apis._runtime import is_header_text
from .apis.feeds_2021_06_30.models import CreateFeedDocumentSpecification, FeedDocumentCompressionAlgorithm
from .apis.reports_2021_06_30.models import ReportDocumentCompressionAlgorithm
from .application.ports import DOCUMENT_PIECE_SIZE
from .domain.documents import DocumentLimits
from .domain.errors import AmazonApiError, DocumentError, NetworkError, ParameterValueError, RequestTimeoutError
from .schemas import LISTINGS_FEED_CONTENT_TYPE, iter_rows, listings_feed_json, parse_document

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Iterator
    from contextlib import AbstractContextManager
    from typing import Self, TypeVar

    from pydantic import BaseModel

    from .schemas import DocumentPart

    _M = TypeVar("_M", bound=BaseModel)

    from .adapters.sp_api_transport import RetryPolicy
    from .apis.feeds_2021_06_30 import FeedsClient
    from .apis.reports_2021_06_30 import ReportsClient
    from .application.ports import Clock, DocumentTransfer

__all__ = [
    "URL_REUSE_SECONDS",
    "DocumentPolicy",
    "FeedDocuments",
    "ReportContent",
    "ReportDocuments",
    "charset_of",
    "gunzip_chunks",
]

# wbits 16 + MAX_WBITS: a gzip header and trailer around the deflate stream.
_GZIP_WBITS = 16 + zlib.MAX_WBITS
_GZIP = frozenset({ReportDocumentCompressionAlgorithm.GZIP, FeedDocumentCompressionAlgorithm.GZIP})
#: A document's compression as its model declares it: the member, or a value added later as text.
_Compression = ReportDocumentCompressionAlgorithm | FeedDocumentCompressionAlgorithm | str | None
#: Seconds a presigned URL is used after it was handed out. Amazon's Feeds and Reports models
#: say "This URL expires after 5 minutes"; one minute is kept in hand.
URL_REUSE_SECONDS = 240.0
# The storage service's answers that a later attempt may not get: a server error or an overload.
_RETRIED_STATUSES = frozenset({HTTPStatus.INTERNAL_SERVER_ERROR, HTTPStatus.BAD_GATEWAY, HTTPStatus.SERVICE_UNAVAILABLE, HTTPStatus.GATEWAY_TIMEOUT})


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


@runtime_checkable
class _Closable(Protocol):
    """A download that can be stopped (a generator is one)."""

    def close(self) -> None:
        """Stop it and release what it holds."""
        ...


@dataclass(frozen=True, slots=True)
class DocumentPolicy:
    """How the document helpers retry a transfer and bound a typed parse: the ``[amazon.documents]`` settings.

    :func:`lib_amazon_api.composition.create_document_policy` builds it from the settings. The
    helpers take it apart from the :class:`~lib_amazon_api.application.ports.DocumentTransfer`, so
    a transfer of your own (or a wrapper around the library's) moves the bytes while the
    configured retries and limits still apply.

    Attributes:
        retry: The number of retries of a failed transfer and the backoff between them.
        limits: The byte limits of a typed parse (``ReportContent.parse`` and ``ReportContent.rows``).
        clock: Measures a URL's age and sleeps the backoff; tests pass a fake one.
    """

    retry: RetryPolicy
    limits: DocumentLimits
    clock: Clock


def _retryable(failure: AmazonApiError) -> bool:
    """Tell whether a later attempt may succeed: a dropped connection, a socket timeout, or a 500, 502, 503 or 504."""
    if isinstance(failure, NetworkError | RequestTimeoutError):
        return True
    return isinstance(failure, DocumentError) and failure.status in _RETRIED_STATUSES


def _closed(pieces: Iterator[bytes]) -> None:
    if isinstance(pieces, _Closable):
        pieces.close()


class _ResumedDownload:
    """One document's download that continues from the next byte after a failure that may pass.

    Iterating it yields the content as stored, in the transfer's pieces, with nothing repeated:
    the offset counts every byte handed on, and a later attempt starts there. Each retry but the
    one after a 403 waits the policy's backoff; when the URL is :data:`URL_REUSE_SECONDS` old by
    then, ``renew`` is asked for a fresh one. The ``content-type`` callback is called by every
    attempt that gets a success answer; the first call names the answer the content began with.
    """

    def __init__(
        self,
        url: str,
        *,
        renew: Callable[[], str],
        transfer: DocumentTransfer,
        policy: DocumentPolicy,
        on_content_type: Callable[[str | None], None] | None = None,
    ) -> None:
        self._url = url
        self._renew = renew
        self._transfer = transfer
        self._policy = policy
        self._issued = policy.clock.monotonic()
        self._on_content_type = on_content_type
        self._offset = 0
        self._retries = 0
        self._renewed_after_refusal = False

    def __iter__(self) -> Iterator[bytes]:
        """Yield the content, retrying the transfer below as the policy allows.

        Raises:
            AmazonApiError: The last failure, when it is not retried or no retry is left; or
                the failure of the call that renews the URL.
        """
        while True:
            pieces = self._attempt()
            try:
                for piece in pieces:
                    self._offset += len(piece)
                    yield piece
            except AmazonApiError as failure:
                if not self._prepare_retry(failure):
                    raise
            else:
                return
            finally:
                _closed(pieces)

    def _attempt(self) -> Iterator[bytes]:
        # start only when above 0: a transfer written before the keyword existed still downloads.
        if self._offset:
            return self._transfer.download(self._url, start=self._offset, on_content_type=self._on_content_type)
        return self._transfer.download(self._url, on_content_type=self._on_content_type)

    def _prepare_retry(self, failure: AmazonApiError) -> bool:
        """Get ready for the next attempt and return True, or return False when there is none."""
        policy, clock = self._policy.retry, self._policy.clock
        if self._retries >= policy.max_retries:
            return False
        if isinstance(failure, DocumentError) and failure.status == HTTPStatus.FORBIDDEN:
            # A refused URL may have expired early; a fresh one is asked for once, at once.
            if self._renewed_after_refusal:
                return False
            self._renewed_after_refusal = True
            self._retries += 1
            self._fresh_url()
            return True
        if not _retryable(failure):
            return False
        self._retries += 1
        clock.sleep(policy.wait(self._retries))
        if clock.monotonic() - self._issued >= URL_REUSE_SECONDS:
            self._fresh_url()
        return True

    def _fresh_url(self) -> None:
        self._url = self._renew()
        self._issued = self._policy.clock.monotonic()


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


def _decoder(compression: _Compression, *, what: str) -> Callable[[Iterable[bytes]], Iterator[bytes]]:
    """Return what decodes content stored with ``compression``; an unknown one is refused before any download."""
    # A value Amazon added after the model was generated arrives as text; it is refused rather
    # than passed on raw.
    if compression is None:
        return iter
    if compression in _GZIP:
        return gunzip_chunks
    raise DocumentError(f"the {what} is compressed with {compression!s}, which is not supported")


def _url(document: _Downloadable, *, operation: str) -> str:
    if not document.url:
        raise DocumentError(f"{operation} answered without a url")
    return document.url


def _renewal(fetch: Callable[[], _Downloadable], *, operation: str) -> Callable[[], str]:
    """Return what asks ``operation`` again for a fresh URL of the same document."""
    return lambda: _url(fetch(), operation=operation)


@dataclass(frozen=True, slots=True)
class _DocumentKind:
    """The call that hands out a document's URL, and what a message calls the document."""

    operation: str
    what: str


_REPORT_DOCUMENT = _DocumentKind(operation="getReportDocument", what="report document")
_FEED_DOCUMENT = _DocumentKind(operation="getFeedDocument", what="feed document")


@dataclass(frozen=True, slots=True)
class _StartedDownload:
    """A download set up but not yet sent: what decompresses its content, and the content as stored."""

    decode: Callable[[Iterable[bytes]], Iterator[bytes]]
    raw: Iterator[bytes]


def _start(
    fetch: Callable[[], _Downloadable],
    *,
    kind: _DocumentKind,
    transfer: DocumentTransfer,
    policy: DocumentPolicy,
    on_content_type: Callable[[str | None], None] | None = None,
) -> _StartedDownload:
    """Ask for the document and set up its download; refuse an answer without a URL or with an unknown compression."""
    document = fetch()
    url = _url(document, operation=kind.operation)
    decode = _decoder(document.compression_algorithm, what=kind.what)
    renew = _renewal(fetch, operation=kind.operation)
    raw = iter(_ResumedDownload(url, renew=renew, transfer=transfer, policy=policy, on_content_type=on_content_type))
    return _StartedDownload(decode=decode, raw=raw)


def _document_content(fetch: Callable[[], _Downloadable], *, kind: _DocumentKind, transfer: DocumentTransfer, policy: DocumentPolicy) -> Iterator[bytes]:
    """Ask for the document, download what it points at and decompress it; refuse an answer without a URL."""
    started = _start(fetch, kind=kind, transfer=transfer, policy=policy)
    try:
        yield from started.decode(started.raw)
    finally:
        _closed(started.raw)


def charset_of(content_type: str | None) -> str | None:
    """Return the ``charset`` parameter of a ``content-type`` header as sent, or None.

    The parameter name is matched in any case, surrounding quotes are removed, and the value is
    returned as written (``UTF-8`` stays ``UTF-8``); it is not checked against any list of
    encodings. An RFC 2231 encoded value (``charset*=``) is reduced to its plain form.

    Args:
        content_type: The header's value, or None when the answer had none.

    Returns:
        The charset, or None when there is no header, no ``charset`` parameter, or an empty one.

    Examples:
        >>> charset_of("text/plain; charset=UTF-8")
        'UTF-8'
        >>> charset_of('text/plain; Charset="utf-8"')
        'utf-8'
        >>> charset_of("text/plain") is None, charset_of(None) is None
        (True, True)
    """
    if content_type is None:
        return None
    header = Message()
    header["content-type"] = content_type
    value = header.get_param("charset")
    if value is None:
        return None
    return collapse_rfc2231_value(value) or None


class ReportContent:
    """A report document being downloaded: the storage service's ``content-type`` and the content.

    Iterate it for the content, decompressed, in pieces of at most 64 KiB, or :meth:`save` it.
    The download has started when it is handed out: the storage service accepted the request
    and its headers are read. Use it in a ``with`` block (or call :meth:`close`) so a download
    not read to the end releases its connection.

    Attributes:
        content_type: The ``content-type`` the storage service answered with, as sent; None when
            it sent none.
        charset: That header's ``charset`` parameter (see :func:`charset_of`), None when absent.
            It describes the content as stored; the content is never decoded to text here, so a
            caller who needs text decodes it with this charset or one it knows for the report type.
            :meth:`parse` and :meth:`rows` read the JSON with it.
        limits: The byte limits :meth:`parse` and :meth:`rows` apply (``[amazon.documents]``).
    """

    def __init__(self, *, pieces: Iterator[bytes], raw: Iterator[bytes], content_type: str | None, limits: DocumentLimits | None = None) -> None:
        """Create the content; :meth:`ReportDocuments.download` does that.

        Args:
            pieces: The decoded content.
            raw: The transfer's download, closed by :meth:`close`.
            content_type: The answer's ``content-type`` header, or None.
            limits: The byte limits of a typed parse; the defaults when None.
        """
        self._pieces = pieces
        self._raw = raw
        self.content_type = content_type
        self.charset = charset_of(content_type)
        self.limits = limits if limits is not None else DocumentLimits()

    def __iter__(self) -> Self:
        """Return the content itself: it is its own iterator."""
        return self

    def __next__(self) -> bytes:
        """Return the next piece of the content, decompressed.

        Raises:
            StopIteration: The content is complete.
            DocumentError: Damaged content, or the storage service failed mid-way.
        """
        return next(self._pieces)

    def __enter__(self) -> Self:
        """Return the content itself; leaving the block closes it."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close the download."""
        self.close()

    def close(self) -> None:
        """Stop the download and release its connection; the rest of the content is not read."""
        _closed(self._raw)

    def save(self, target: Path) -> int:
        """Write the rest of the content to ``target``, as :meth:`ReportDocuments.save` does.

        Args:
            target: The file to write.

        Returns:
            The number of bytes written.

        Raises:
            DocumentError: Damaged content, or the storage service failed mid-way.
            OSError: ``target`` cannot be written.
        """
        return _write(self, target)

    def parse(self, model: type[_M]) -> _M:
        """Read the rest of the content, a JSON report, into its root model (:func:`~lib_amazon_api.schemas.parse_document`).

        Args:
            model: The report's root model, for example ``SellerSalesAndTrafficReport``
                (:func:`~lib_amazon_api.schemas.report_model` finds it by report type).

        Returns:
            The validated model.

        Raises:
            DocumentError: The document is longer than ``limits.max_document_bytes`` (refused
                before the rest is read), is not valid JSON or does not fit the model, the charset
                is not supported, the content is damaged, or the storage service failed mid-way.
        """
        return parse_document(self, model, charset=self.charset, limits=self.limits)

    def rows(self, model: type[BaseModel]) -> Iterator[DocumentPart]:
        """Hand out the rest of the content, a JSON report, row by row (:func:`~lib_amazon_api.schemas.iter_rows`).

        Memory stays flat whatever the report's size: one row and one piece are held at a time.

        Args:
            model: The report's root model.

        Yields:
            ``(attribute name, value)``: a row model per element of a root array, and each other
            root member (the report specification) once.

        Raises:
            DocumentError: A row longer than ``limits.max_row_bytes``, content that is not a JSON
                object of rows or is cut short, a row that does not fit its model, an unsupported
                charset, damaged content, or a failure of the storage service mid-way.
        """
        return iter_rows(self, model, charset=self.charset, limits=self.limits)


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
    part_file = Path(name)
    written = 0
    try:
        with os.fdopen(handle, "wb") as out:
            for chunk in chunks:
                out.write(chunk)
                written += len(chunk)
        part_file.replace(target)
    finally:
        # A failure leaves the previous target untouched and no partial file behind.
        part_file.unlink(missing_ok=True)
    return written


def _file_chunks(stream: IO[bytes]) -> Iterator[bytes]:
    while piece := stream.read(DOCUMENT_PIECE_SIZE):
        yield piece


@contextmanager
def _file_content(path: Path) -> Generator[tuple[Iterable[bytes], int], None, None]:
    with path.open("rb") as stream:
        yield _file_chunks(stream), os.fstat(stream.fileno()).st_size


@contextmanager
def _spooled_content(spool: IO[bytes]) -> Generator[tuple[Iterable[bytes], int], None, None]:
    length = spool.seek(0, os.SEEK_END)
    spool.seek(0)
    yield _file_chunks(spool), length


@contextmanager
def _given_content(chunks: Iterable[bytes], size: int) -> Generator[tuple[Iterable[bytes], int], None, None]:
    yield chunks, size


@dataclass(frozen=True, slots=True)
class _UploadBody:
    """The content of one upload: each ``opened()`` reads it from its start, with its length.

    Attributes:
        opened: Opens the content for one attempt.
        replayable: A second ``opened()`` gives the same bytes again (false for an iterable
            given with ``size``, which is read once).
    """

    opened: Callable[[], AbstractContextManager[tuple[Iterable[bytes], int]]]
    replayable: bool


@contextmanager
def _upload_body(source: Path | bytes | Iterable[bytes], *, size: int | None) -> Generator[_UploadBody, None, None]:
    """Yield ``source`` as an upload body; an iterable without ``size`` is spooled into a temporary file kept for the block."""
    if isinstance(source, Path):
        yield _UploadBody(opened=partial(_file_content, source), replayable=True)
    elif isinstance(source, bytes):
        yield _UploadBody(opened=partial(_given_content, (source,), len(source)), replayable=True)
    elif size is not None:
        yield _UploadBody(opened=partial(_given_content, source, size), replayable=False)
    else:
        with tempfile.TemporaryFile() as spool:
            for chunk in source:
                spool.write(chunk)
            yield _UploadBody(opened=partial(_spooled_content, spool), replayable=True)


@dataclass(frozen=True, slots=True)
class _UploadTarget:
    """Where one upload goes: the feed document, its presigned URL and the content type it was created for."""

    feed_document_id: str
    url: str
    content_type: str


def _why_not_again(body: _UploadBody, *, retries: int, retry: RetryPolicy, age: float) -> str | None:
    """Return why a failed upload is not sent again, or None when it is (after a wait that leaves ``age``)."""
    if not body.replayable:
        return "an iterable given with size= is read once and cannot be sent again"
    if retries >= retry.max_retries:
        return f"no retry is left of the {retry.max_retries} allowed ([amazon.documents] max_retries)"
    if age >= URL_REUSE_SECONDS:
        return f"its URL would be older than {URL_REUSE_SECONDS:g} seconds, and a new URL would mean a new feed document"
    return None


#: Why an upload the storage service answered 403 is not sent again. S3 answers 403 to a presigned
#: URL that has expired, which can happen before URL_REUSE_SECONDS on the library's clock: the
#: monotonic clock does not count the time a machine spends suspended or paused.
_URL_REFUSED = "the storage service refused the URL, as it does once the URL has expired"


def _put(target: _UploadTarget, *, body: _UploadBody, transfer: DocumentTransfer, policy: DocumentPolicy) -> None:
    """PUT ``body`` to ``target``'s URL; send it again to the same URL after a failure that may pass, while that URL is young enough.

    Raises:
        DocumentError: The retried kind of failure, when it is not sent again, or a 403 for the
            URL; names the feed document and says to call ``upload()`` again.
        lib_amazon_api.domain.errors.AmazonApiError: Any other failure, as the transfer raised it.
    """
    retry, clock = policy.retry, policy.clock
    issued = clock.monotonic()
    retries = 0
    while True:
        try:
            with body.opened() as (chunks, length):
                transfer.upload(target.url, content_type=target.content_type, chunks=chunks, size=length)
        except AmazonApiError as failure:
            url_refused = isinstance(failure, DocumentError) and failure.status == HTTPStatus.FORBIDDEN
            if not url_refused and not _retryable(failure):
                raise
            wait = retry.wait(retries + 1)
            reason = _URL_REFUSED if url_refused else _why_not_again(body, retries=retries, retry=retry, age=clock.monotonic() - issued + wait)
            if reason is not None:
                raise _upload_failed(target, failure=failure, reason=reason) from failure
            retries += 1
            clock.sleep(wait)
        else:
            return


def _upload_failed(target: _UploadTarget, *, failure: AmazonApiError, reason: str) -> DocumentError:
    """Return the refusal of an upload that is not sent again: it names the feed document and what to do."""
    status = failure.status if isinstance(failure, DocumentError) else None
    message = f"the upload of feed document {target.feed_document_id} failed ({failure}); {reason}: call upload() again, which creates a new feed document"
    return DocumentError(message, status=status)


class ReportDocuments:
    """Downloads report documents through their presigned URL."""

    def __init__(self, *, reports: ReportsClient, transfer: DocumentTransfer, policy: DocumentPolicy) -> None:
        """Create the helper.

        Args:
            reports: The Reports API client (2021-06-30).
            transfer: Moves the content; build one with
                :func:`lib_amazon_api.composition.create_document_transfer`.
            policy: The retries and parse limits; build it with
                :func:`lib_amazon_api.composition.create_document_policy`.
        """
        self._reports = reports
        self._transfer = transfer
        self._policy = policy

    def download(self, report_document_id: str) -> ReportContent:
        """Call ``getReportDocument`` and start the download of the report's content.

        Returns once the storage service accepted the request, so the answer's ``content-type``
        and charset can be read before the content.

        Args:
            report_document_id: The id ``getReport`` returned as ``reportDocumentId``.

        Returns:
            The content; use it in a ``with`` block.

        Raises:
            DocumentError: No URL in the answer, an unknown compression (refused before the
                download), or the storage service refused (after the retries the policy allows).
            lib_amazon_api.domain.errors.AmazonApiError: The ``getReportDocument`` call failed.
        """
        fetch = partial(self._reports.get_report_document, report_document_id=report_document_id)
        answered: list[str | None] = []
        started = _start(fetch, kind=_REPORT_DOCUMENT, transfer=self._transfer, policy=self._policy, on_content_type=answered.append)
        raw = started.raw
        # The first piece is read now: a download sends its request only when it is first asked
        # for a piece, and the header arrives with that answer. It is handed on, not dropped.
        first = next(raw, None)
        begun = raw if first is None else chain((first,), raw)
        return ReportContent(pieces=started.decode(begun), raw=raw, content_type=answered[0] if answered else None, limits=self._policy.limits)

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
        with self.download(report_document_id) as content:
            yield from content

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
        with self.download(report_document_id) as content:
            return content.save(target)


class FeedDocuments:
    """Uploads feed content and downloads feed processing reports through presigned URLs."""

    def __init__(self, *, feeds: FeedsClient, transfer: DocumentTransfer, policy: DocumentPolicy) -> None:
        """Create the helper.

        Args:
            feeds: The Feeds API client (2021-06-30).
            transfer: Moves the content; build one with
                :func:`lib_amazon_api.composition.create_document_transfer`.
            policy: The retries and parse limits; build it with
                :func:`lib_amazon_api.composition.create_document_policy`.
        """
        self._feeds = feeds
        self._transfer = transfer
        self._policy = policy

    def upload(self, source: Path | bytes | Iterable[bytes], *, content_type: str, size: int | None = None) -> str:
        """Create a feed document and upload its content.

        Args:
            source: A file, the content itself, or the content as an iterable of bytes.
            content_type: The feed's content type, for example
                ``text/tab-separated-values; charset=UTF-8``; the upload is sent with it.
            size: The total length of an iterable ``source``. Without it the content is spooled
                to a temporary file first (before ``createFeedDocument``), because the storage
                service needs the length before the body. Ignored for a file or bytes. An
                iterable given with ``size`` is read once, so its upload is not retried.

        Returns:
            The ``feedDocumentId`` to pass to ``createFeed`` as ``inputFeedDocumentId``.

        Raises:
            DocumentError: No id or URL in the answer, or the storage service refused; after a
                failure that is retried, when no retry is left, the URL is too old to send again,
                or the source cannot be read again, the message names the feed document and the
                caller may call ``upload()`` again (which creates a new feed document).
            lib_amazon_api.domain.errors.AmazonApiError: The ``createFeedDocument`` call failed,
                or the upload failed in another way.
            OSError: ``source`` cannot be read.
            lib_amazon_api.domain.errors.ParameterValueError: ``content_type`` holds a character
                other than printable ASCII (it is sent as a header); nothing was sent.
        """
        if not is_header_text(content_type):
            raise ParameterValueError("FeedDocuments.upload: content_type must be printable ASCII, without line breaks or control characters")
        with _upload_body(source, size=size) as body:
            created = self._feeds.create_feed_document(body=CreateFeedDocumentSpecification(content_type=content_type))
            if not created.feed_document_id or not created.url:
                raise DocumentError("createFeedDocument answered without a feedDocumentId and url")
            target = _UploadTarget(feed_document_id=created.feed_document_id, url=created.url, content_type=content_type)
            _put(target, body=body, transfer=self._transfer, policy=self._policy)
        return created.feed_document_id

    def upload_listings_feed(self, header: object, messages: Iterable[object]) -> str:
        """Check a ``JSON_LISTINGS_FEED`` against its models and upload it (:func:`~lib_amazon_api.schemas.listings_feed_json`).

        The JSON is written message by message, never built as one string, and spooled to a
        temporary file before ``createFeedDocument``: a message that breaks its model is refused
        before anything is sent. The upload goes with ``content_type``
        :data:`~lib_amazon_api.schemas.LISTINGS_FEED_CONTENT_TYPE`; pass the same value to
        ``createFeed``'s document. For a built ``ListingsFeed`` pass ``feed.header, feed.messages``.

        Args:
            header: The feed's ``Header`` (``lib_amazon_api.schemas.feeds.listings_feed_schema_v2``).
            messages: The messages (models of the feed or of the single-message schema, or
                mappings); an iterator is read once, so a generator keeps the feed out of memory.

        Returns:
            The ``feedDocumentId`` to pass to ``createFeed`` (feed type ``JSON_LISTINGS_FEED``).

        Raises:
            pydantic.ValidationError: The header or a message does not fit its model.
            RequestLimitError: A field is outside its limits, or the feed holds no message or
                more than 25,000.
            DocumentError: See :meth:`upload`.
            lib_amazon_api.domain.errors.AmazonApiError: The ``createFeedDocument`` call failed.
        """
        return self.upload(listings_feed_json(header, messages), content_type=LISTINGS_FEED_CONTENT_TYPE)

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
        fetch = partial(self._feeds.get_feed_document, feed_document_id=feed_document_id)
        yield from _document_content(fetch, kind=_FEED_DOCUMENT, transfer=self._transfer, policy=self._policy)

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
