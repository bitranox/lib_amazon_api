"""Read report documents into their typed models: whole, or row by row with flat memory.

Every report document and the feed processing report is one JSON object whose members are a
report specification (or a header, a summary) and one to three arrays of rows. Two ways in:

- :func:`parse_document` validates the whole document into its root model. It holds the document
  and the model at once, so it counts the bytes while reading and refuses a document longer than
  :attr:`~lib_amazon_api.domain.documents.DocumentLimits.max_document_bytes` before the rest is read.
- :func:`iter_rows` cuts the document with a byte scanner and validates each element of a root
  array on its own, so it holds one row and one input piece whatever the document's size. Every
  other root member (the report specification) is validated and handed out once, where the
  document has it. A row or member longer than
  :attr:`~lib_amazon_api.domain.documents.DocumentLimits.max_row_bytes` is refused: a document
  cut short inside a string would otherwise read as one endless row.

The scanner reads only the bytes ``{ } [ ] " \\ , :`` and white space; JSON itself (numbers,
escapes, the text of strings) is read by pydantic-core, one row at a time. That holds for UTF-8
and for every charset that keeps each byte below 0x80 the ASCII character it is (US-ASCII,
ISO-8859-x, windows-125x); see :func:`parse_document` for the charset rule.
"""

from __future__ import annotations

import codecs
import functools
import re
import types
import typing
from typing import TYPE_CHECKING, NamedTuple, TypeVar

from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from ..apis._runtime import FiniteJsonValue
from ..domain.documents import DocumentLimits
from ..domain.errors import DocumentError, shown_text
from ._entries import Audience
from ._problems import problems, strict_json
from ._registry import REPORTS

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from typing_extensions import TypeForm

    #: What turns the bytes of one row into the input pydantic-core reads: the bytes themselves
    #: for UTF-8, text decoded with the declared charset for a single-byte one.
    _Decode = Callable[[bytes | bytearray], bytes | bytearray | str]

__all__ = ["DocumentPart", "iter_rows", "parse_document", "report_model"]

_M = TypeVar("_M", bound=BaseModel)

_NON_SPACE = re.compile(rb"[^ \t\r\n]")
_IN_STRING = re.compile(rb'["\\]')
# What the structure scan passes in one match: bytes that are neither quote nor bracket, and whole
# strings that hold no escape and end in the same piece. Every repeat is possessive (++, *+): a
# string with an escape is scanned once and then left to _string_end, never backtracked over byte
# by byte, and sre keeps no state per repetition of the group. A plain * there keeps about 115 bytes
# per repetition, which a row of many short strings turns into hundreds of megabytes.
_PLAIN_RUN = re.compile(rb'(?:[^"\[\]{}]++|"[^"\\]*+")*+')
_SCALAR_END = re.compile(rb"[ \t\r\n,\]}]")
_UTF8_BOM = codecs.BOM_UTF8
_OPENERS = frozenset(b"{[")
_QUOTE = ord('"')
_BACKSLASH = ord("\\")
_ASCII = bytes(range(128))
# A member the model does not declare: any JSON value but NaN and infinity, as a model's own undeclared fields.
_JSON_VALUE: TypeAdapter[JsonValue] = TypeAdapter(FiniteJsonValue)

#: The single-byte text charsets a document may name besides UTF-8, by Python's canonical codec
#: name. A list rather than a behaviour probe: escape-decoding codecs (raw_unicode_escape,
#: unicode_escape) and shift-state ones (iso2022_jp) also decode each byte alone and keep ASCII,
#: yet they turn bytes the scanner reads as string text into quotes and new fields; and a codec
#: that is no text codec (base64, idna) cannot be probed without raising.
_SINGLE_BYTE_CHARSETS = frozenset(
    {
        *(f"iso8859-{part}" for part in (*range(1, 12), *range(13, 17))),
        *(f"cp{page}" for page in range(1250, 1259)),
        *(f"cp{page}" for page in (437, 720, 737, 775, 850, 852, 855, 856, 857, 858, 860, 861, 862, 863, 865, 866, 869, 874)),
        "cp1006",
        "cp1125",
        "koi8-r",
        "koi8-t",
        "koi8-u",
        "kz1048",
        "ptcp154",
        "tis-620",
        "hp-roman8",
        *(f"mac-{name}" for name in ("arabic", "croatian", "cyrillic", "farsi", "greek", "iceland", "latin2", "roman", "romanian", "turkish")),
    }
)


class DocumentPart(NamedTuple):
    """One piece of a document as :func:`iter_rows` hands it out.

    Attributes:
        name: The root model's attribute the piece belongs to (``sales_and_traffic_by_asin``);
            for a member the model does not declare, its name in the document.
        value: For an element of a root array, that element (a row model); for any other root
            member, its whole value, validated as the model declares it (a report
            specification model, or None where the document has ``null``). A member the model
            does not declare is a JSON value.
    """

    name: str
    value: object


class _Member(NamedTuple):
    """How :func:`iter_rows` reads one root member: its attribute name and the types of its value and of its rows."""

    name: str
    whole: TypeAdapter[object]
    row: TypeAdapter[object] | None


class _Layout(NamedTuple):
    """A root model's members by their name in the document."""

    members: dict[str, _Member]


def _item_type(annotation: TypeForm[object]) -> TypeForm[object] | None:
    """Return ``T`` for an annotation of ``list[T]`` or ``list[T] | None``, else None."""
    if typing.get_origin(annotation) is list:
        return typing.get_args(annotation)[0]
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        lists = [arg for arg in typing.get_args(annotation) if typing.get_origin(arg) is list]
        if len(lists) == 1:
            return typing.get_args(lists[0])[0]
    return None


@functools.lru_cache(maxsize=64)
def _layout(model: type[BaseModel]) -> _Layout:
    members: dict[str, _Member] = {}
    for name, field in model.model_fields.items():
        alias = field.validation_alias if isinstance(field.validation_alias, str) else (field.alias or name)
        annotation: TypeForm[object] = JsonValue if field.annotation is None else field.annotation
        item = _item_type(annotation)
        whole: TypeAdapter[object] = TypeAdapter(annotation)
        row: TypeAdapter[object] | None = None if item is None else TypeAdapter(item)
        members[alias] = _Member(name=name, whole=whole, row=row)
    return _Layout(members=members)


def _unknown_member(name: str) -> _Member:
    return _Member(name=name, whole=typing.cast("TypeAdapter[object]", _JSON_VALUE), row=typing.cast("TypeAdapter[object]", _JSON_VALUE))


def _ascii_preserving_single_byte(name: str) -> bool:
    """Tell whether codec ``name`` decodes each byte alone, and bytes below 0x80 as ASCII."""
    if _ASCII.decode(name, errors="replace") != _ASCII.decode("ascii"):
        return False
    for byte in range(128, 256):
        decoder = codecs.getincrementaldecoder(name)(errors="replace")
        if len(decoder.decode(bytes((byte,)), final=False)) != 1:
            return False
    return True


@functools.lru_cache(maxsize=32)
def _decoder(charset: str | None) -> _Decode:
    """Return how the bytes of a document in ``charset`` reach pydantic-core.

    Raises:
        DocumentError: The charset is unknown, or not UTF-8, US-ASCII or one of the single-byte
            text charsets in ``_SINGLE_BYTE_CHARSETS``: one whose multi-byte characters may hold a
            byte the scanner reads as structure (Shift_JIS, Big5, GB18030, UTF-16 and the like),
            one that rewrites ASCII bytes (unicode_escape, ISO-2022-JP), or a codec that is no text
            codec (base64, idna).
    """
    if charset is None:
        return _same
    try:
        name = codecs.lookup(charset).name
    except LookupError:
        raise DocumentError(f"the document's charset '{shown_text(charset)}' is unknown") from None
    if name in ("utf-8", "utf-8-sig", "ascii"):
        return _same
    if name not in _SINGLE_BYTE_CHARSETS or not _ascii_preserving_single_byte(name):
        raise DocumentError(
            f"the document's charset '{shown_text(charset)}' is not supported: JSON is read as UTF-8 or one of the supported single-byte charsets "
            "(ISO-8859-x, windows-125x, the DOS code pages, KOI8, the Mac code pages and a few more); "
            "decode the content yourself and pass it encoded as UTF-8"
        )
    return functools.partial(_decoded, codec=name)


def _same(raw: bytes | bytearray) -> bytes | bytearray | str:
    return raw


def _decoded(raw: bytes | bytearray, *, codec: str) -> bytes | bytearray | str:
    try:
        return raw.decode(codec)
    except UnicodeDecodeError as exc:
        reason = exc.reason
    raise DocumentError(f"the document holds a byte that is not {codec}: {reason}")


class _Source:
    """The document's bytes, read piece by piece; the scanner's position in the current piece."""

    def __init__(self, chunks: Iterable[bytes]) -> None:
        self._chunks = iter(chunks)
        self._buffer = b""
        self._position = 0

    def _next(self) -> bool:
        """Move to the next non-empty piece; False at the end of the document."""
        for chunk in self._chunks:
            if chunk:
                self._buffer, self._position = bytes(chunk), 0
                return True
        self._buffer, self._position = b"", 0
        return False

    def peek(self) -> int | None:
        """Skip white space; return the next byte without taking it, or None at the end."""
        while True:
            found = _NON_SPACE.search(self._buffer, self._position)
            if found is not None:
                self._position = found.start()
                return self._buffer[self._position]
            if not self._next():
                return None

    def skip(self) -> None:
        """Take the byte :meth:`peek` returned."""
        self._position += 1

    def skip_bom(self) -> None:
        """Take a UTF-8 byte order mark at the very start, which RFC 8259 lets a parser ignore."""
        while len(self._buffer) - self._position < len(_UTF8_BOM):
            rest = self._buffer[self._position :]
            if not self._next():
                self._buffer = rest
                break
            self._buffer = rest + self._buffer
        if self._buffer.startswith(_UTF8_BOM, self._position):
            self._position += len(_UTF8_BOM)

    def value(self, *, limit: int, what: str) -> bytes:
        """Cut the JSON value that starts at the next non-space byte and return its bytes.

        Strings, escapes and nesting are followed across pieces; the value is not checked (pydantic-core does that).

        Raises:
            DocumentError: The document ends inside the value, or the value is longer than ``limit``.
        """
        first = self.peek()
        if first is None:
            raise DocumentError(f"the document ends before {what}: it was cut short")
        scanner = _ValueScanner(scalar=first not in _OPENERS and first != _QUOTE)
        parts: list[bytes] = []
        size = 0
        # Where the scan resumes may lie past where the value's bytes resume: an escaped
        # character that begins a piece belongs to the value but is not scanned.
        scan_from = start = self._position
        while True:
            end = scanner.scan(self._buffer, scan_from)
            stop = len(self._buffer) if end is None else end
            size += stop - start
            if size > limit:
                raise DocumentError(f"{what} is longer than {limit} bytes ([amazon.documents] max_row_bytes); the document may be broken")
            parts.append(self._buffer[start:stop])
            self._position = stop
            if end is not None:
                return b"".join(parts)
            if not self._next():
                if scanner.scalar:
                    return b"".join(parts)
                raise DocumentError(f"the document ends inside {what}: it was cut short")
            start, scan_from = 0, scanner.carry()


class _ValueScanner:
    """Finds where one JSON value ends: nesting depth, whether inside a string, an escape split across pieces."""

    def __init__(self, *, scalar: bool) -> None:
        self.scalar = scalar
        self._depth = 0
        self._in_string = False
        self._skip = 0

    def carry(self) -> int:
        """Return where the scan resumes in the next piece (past the character an escape at the end of the last piece left)."""
        skip, self._skip = self._skip, 0
        return skip

    def scan(self, buffer: bytes, position: int) -> int | None:
        """Return the end (exclusive) of the value in ``buffer``, or None when it goes on past it."""
        if self.scalar:
            found = _SCALAR_END.search(buffer, position)
            return None if found is None else found.start()
        while True:
            step = self._string_end(buffer, position) if self._in_string else self._structure_step(buffer, position)
            if step is None:
                return None
            position, done = step
            if done:
                return position

    def _string_end(self, buffer: bytes, position: int) -> tuple[int, bool] | None:
        """Pass the rest of a string (or one escape in it); None when the piece ends first."""
        found = _IN_STRING.search(buffer, position)
        if found is None:
            return None
        if buffer[found.start()] == _BACKSLASH:
            # The escaped character is skipped whatever it is; it may lie in the next piece.
            after = found.end() + 1
            if after > len(buffer):
                self._skip = after - len(buffer)
                return None
            return after, False
        self._in_string = False
        return found.end(), not self._depth

    def _structure_step(self, buffer: bytes, position: int) -> tuple[int, bool] | None:
        """Pass to the next bracket, or the next string with an escape or past the piece, and follow it; None when the piece ends first."""
        at = position
        # At depth 0 the scan stands on the value's first byte; a string value ends with its own
        # closing quote, so it is never passed whole as part of a run.
        if self._depth:
            passed = _PLAIN_RUN.match(buffer, position)
            # The pattern matches an empty run too, so a match is always found.
            at = passed.end() if passed is not None else position
        if at == len(buffer):
            return None
        byte = buffer[at]
        if byte == _QUOTE:
            self._in_string = True
        elif byte in _OPENERS:
            self._depth += 1
        else:
            # A closer of the other kind also counts: pydantic-core refuses the mismatch when it reads the row.
            self._depth -= 1
        return at + 1, self._depth <= 0 and not self._in_string


def _validated(adapter: TypeAdapter[object], text: bytes | bytearray | str, *, what: str) -> object:
    """Read ``text`` as JSON and validate it; neither the input nor a value from it reaches the error."""
    try:
        parsed = strict_json(text)
    except ValueError as exc:
        problem = str(exc)
    else:
        try:
            return adapter.validate_python(parsed)
        except ValidationError as exc:
            problem = problems(exc)
    raise DocumentError(f"{what} does not fit its model: {problem}")


def _names_non_finite(text: bytes | bytearray | str) -> bool:
    """Tell whether ``NaN`` or ``Infinity`` occurs anywhere in ``text``, in a string or not."""
    if isinstance(text, str):
        return "NaN" in text or "Infinity" in text
    return b"NaN" in text or b"Infinity" in text


def _validated_document(adapter: TypeAdapter[object], text: bytes | bytearray | str, *, what: str) -> object:
    """As :func:`_validated`, straight from the text to the model when the text cannot hold ``NaN`` or ``Infinity``.

    ``validate_json`` skips the JSON tree :func:`strict_json` builds first, which lowers the peak
    memory (the tree is not held beside the model); it is not faster. It reads ``NaN`` and
    ``Infinity`` as floats, which the model refuses where they stand, while :func:`strict_json`
    refuses the text: so that a document is refused in the same words whole or row by row
    (:func:`iter_rows` reads through :func:`strict_json`), only a text in which neither word occurs,
    in a string or not, takes the direct path; any other is read as :func:`_validated` reads it. A
    number past a double's range (``1e400``) is refused by the model on either path.
    """
    if _names_non_finite(text):
        return _validated(adapter, text, what=what)
    try:
        return adapter.validate_json(text)
    except ValidationError as exc:
        invalid = [error for error in exc.errors(include_url=False, include_input=False) if error["type"] == "json_invalid"]
        # The same words strict_json gives for text that is not JSON: the reader's own message.
        problem = str(invalid[0].get("ctx", {}).get("error", "")) if invalid else problems(exc)
    raise DocumentError(f"{what} does not fit its model: {problem}")


def _name(raw: bytes, decode: _Decode) -> str:
    try:
        name = strict_json(decode(raw))
    except ValueError as exc:
        problem = str(exc)
    else:
        if isinstance(name, str):
            return name
        problem = "not a string"
    raise DocumentError(f"a member name of the document is not valid: {problem}")


def _expect(source: _Source, byte: bytes, *, what: str) -> None:
    found = source.peek()
    if found is None:
        raise DocumentError(f"the document ends before {what}: it was cut short")
    if found != byte[0]:
        raise DocumentError(f"the document is not a JSON object of rows: expected {byte.decode()!r} {what}, found {bytes((found,))!r}")
    source.skip()


def _after(source: _Source, *, closer: bytes, what: str) -> bool:
    """Take the ``,`` before the next entry (True) or the closing byte (False)."""
    found = source.peek()
    if found is None:
        raise DocumentError(f"the document ends inside {what}: it was cut short")
    source.skip()
    if found == ord(","):
        return True
    if found == closer[0]:
        return False
    raise DocumentError(f"the document is not valid JSON: expected ',' or {closer.decode()!r} in {what}, found {bytes((found,))!r}")


def _opens(source: _Source, closer: bytes) -> bool:
    """Tell whether the object or array just opened has an entry (False when it closes at once)."""
    if source.peek() == closer[0]:
        source.skip()
        return False
    return True


def _rows(source: _Source, name: str, row: TypeAdapter[object], *, limits: DocumentLimits, decode: _Decode) -> Iterator[DocumentPart]:
    """Hand out each element of the root array ``name``, the ``[`` already taken."""
    index = 0
    # The name of a member the model does not declare is the document's text.
    shown = shown_text(name)
    more = _opens(source, b"]")
    while more:
        what = f"row {index} of {shown}"
        raw = source.value(limit=limits.max_row_bytes, what=what)
        yield DocumentPart(name, _validated(row, decode(raw), what=what))
        index += 1
        more = _after(source, closer=b"]", what=f"the array {shown}")


def _member_parts(source: _Source, layout: _Layout, *, limits: DocumentLimits, decode: _Decode) -> Iterator[DocumentPart]:
    """Hand out one root member: each row of an array, or the whole value."""
    raw_name = source.value(limit=limits.max_row_bytes, what="a member name")
    if not raw_name.startswith(b'"'):
        raise DocumentError("the document is not valid JSON: a member name must be a string")
    name = _name(raw_name, decode)
    member = layout.members.get(name)
    if member is None:
        member = _unknown_member(name)
    _expect(source, b":", what=f"after the member name '{shown_text(name)}'")
    if source.peek() == ord("[") and member.row is not None:
        source.skip()
        yield from _rows(source, member.name, member.row, limits=limits, decode=decode)
        return
    what = f"the member {shown_text(member.name)}"
    raw = source.value(limit=limits.max_row_bytes, what=what)
    yield DocumentPart(member.name, _validated(member.whole, decode(raw), what=what))


def iter_rows(chunks: Iterable[bytes], *, model: type[BaseModel], charset: str | None = None, limits: DocumentLimits | None = None) -> Iterator[DocumentPart]:
    """Hand out a document's rows one by one, each validated into its row model; memory stays flat.

    Each element of a root array is cut from the content and validated alone, and handed out as
    ``(attribute name, row model)``. Every other root member is validated as the root model
    declares it and handed out once, where the document has it: in Amazon's reports the report
    specification comes before the rows. Peak memory is one row and one input piece, whatever the
    document's size. Nothing is checked against the root model as a whole (it has no required
    member: every report model is parse-only).

    Args:
        chunks: The content, for example a :class:`~lib_amazon_api.documents.ReportContent` or
            :meth:`~lib_amazon_api.documents.FeedDocuments.result_chunks`.
        model: The document's root model, for example ``SellerSalesAndTrafficReport``
            (:func:`report_model` finds it by report type).
        charset: The content's charset (``ReportContent.charset``); None reads UTF-8, as JSON is
            exchanged (RFC 8259). See :func:`parse_document`.
        limits: The byte limits; ``max_row_bytes`` bounds each row and each other member.

    Yields:
        One :class:`DocumentPart` per row and per other root member, in document order.

    Raises:
        DocumentError: The content is not a JSON object, is cut short, holds a row longer than
            ``max_row_bytes``, a row that does not fit its model (the message names the row and
            the field, never a value), or the charset is not supported.

    Examples:
        >>> from lib_amazon_api.schemas.reports.vendor_sales_report import VendorSalesReport
        >>> content = [b'{"reportSpecification": {"reportType": "GET_VENDOR_SALES_REPORT"}, "salesByAsin": [',
        ...            b'{"asin": "B0EXAMPLE1"}, {"asin": "B0EXAMPLE2"}]}']
        >>> [(part.name, type(part.value).__name__) for part in iter_rows(content, model=VendorSalesReport)]
        [('report_specification', 'ReportSpecification'), ('sales_by_asin', 'SalesByAsin'), ('sales_by_asin', 'SalesByAsin')]
    """
    chosen = limits or DocumentLimits()
    decode = _decoder(charset)
    layout = _layout(model)
    source = _Source(chunks)
    if decode is _same:
        source.skip_bom()
    _expect(source, b"{", what="at the start of the document")
    more = _opens(source, b"}")
    while more:
        yield from _member_parts(source, layout, limits=chosen, decode=decode)
        more = _after(source, closer=b"}", what="the document")
    if source.peek() is not None:
        raise DocumentError("the document is not valid JSON: data follows its end")


def _held(chunks: Iterable[bytes], limit: int) -> bytearray:
    """Read the whole content, refusing it as soon as it passes ``limit`` bytes."""
    held = bytearray()
    for chunk in chunks:
        if len(held) + len(chunk) > limit:
            raise DocumentError(
                f"the document is longer than {limit} bytes ([amazon.documents] max_document_bytes): read it row by row with iter_rows, or raise the limit"
            )
        held += chunk
    return held


def parse_document(chunks: Iterable[bytes], *, model: type[_M], charset: str | None = None, limits: DocumentLimits | None = None) -> _M:
    """Validate a whole document into its root model.

    The content is counted while it is read and refused once it passes ``max_document_bytes``,
    before the rest is read: a whole parse holds the document and its model at once, so memory
    grows with the document. Use :func:`iter_rows` for a document of any size.

    Charsets: JSON is exchanged as UTF-8 (RFC 8259), which is what None reads. A document declared
    in one of the supported single-byte charsets (ISO-8859-x, windows-125x, the DOS code pages,
    KOI8, the Mac code pages and a few more) is decoded with it; a single-byte charset off that
    list is refused even when it keeps ASCII. Any other charset is refused before anything is
    parsed too: in Shift_JIS, Big5, GB18030 or UTF-16 a byte of a multi-byte character may equal
    ``"`` or ``\\``, which the row scanner of :func:`iter_rows` would take for structure; an
    escape-decoding or shift-state codec (unicode_escape, ISO-2022-JP) turns text the scanner kept
    inside one string into quotes; a codec that is no text codec (base64, idna) decodes nothing.
    Both functions follow one rule.

    Args:
        chunks: The content, for example a :class:`~lib_amazon_api.documents.ReportContent`.
        model: The document's root model.
        charset: The content's charset (``ReportContent.charset``); None reads UTF-8.
        limits: The byte limits; ``max_document_bytes`` bounds the document.

    Returns:
        The validated model.

    Raises:
        DocumentError: The document is longer than ``max_document_bytes``, is not valid JSON, does
            not fit the model (the message names the fields, never a value), or the charset is not
            supported.

    Examples:
        >>> from lib_amazon_api.schemas.reports.vendor_sales_report import VendorSalesReport
        >>> report = parse_document([b'{"salesByAsin": [{"asin": "B0EXAMPLE1"}]}'], model=VendorSalesReport)
        >>> report.sales_by_asin[0].asin
        'B0EXAMPLE1'
    """
    chosen = limits or DocumentLimits()
    decode = _decoder(charset)
    held = _held(chunks, chosen.max_document_bytes)
    if decode is _same and held.startswith(_UTF8_BOM):
        del held[: len(_UTF8_BOM)]
    parsed = _validated_document(typing.cast("TypeAdapter[object]", _root_adapter(model)), decode(held), what="the document")
    return typing.cast("_M", parsed)


@functools.lru_cache(maxsize=64)
def _root_adapter(model: type[BaseModel]) -> TypeAdapter[BaseModel]:
    return TypeAdapter(model)


def _check_audience(audience: object) -> None:
    # Typed as Audience, but a caller without a type checker can pass "vendor", which equals the
    # member and would pass, while "Vendor" would read as a missing audience; refuse both alike.
    if not isinstance(audience, Audience):
        raise TypeError(f"the audience {audience!r} is a {type(audience).__name__}; pass an Audience, for example Audience.VENDOR")


def report_model(report_type: str, *, audience: Audience | None = None) -> type[BaseModel]:
    """Return the root model of a report type's document, from the schema registry.

    Args:
        report_type: The report type, as ``createReport`` names it (``GET_SALES_AND_TRAFFIC_REPORT``).
        audience: :attr:`Audience.SELLER` or :attr:`Audience.VENDOR`; needed only where two
            schemas serve one report type (``GET_COUPON_PERFORMANCE_REPORT``), ignored elsewhere.

    Returns:
        The root model class.

    Raises:
        LookupError: No schema in Amazon's spec models the report type (most report types are
            tab-separated or XML, not JSON), or the type needs an audience that was not given.
        TypeError: ``audience`` is a text instead of an :class:`Audience`.

    Examples:
        >>> report_model("GET_SALES_AND_TRAFFIC_REPORT").__name__
        'SellerSalesAndTrafficReport'
        >>> from lib_amazon_api.schemas import Audience
        >>> report_model("GET_COUPON_PERFORMANCE_REPORT", audience=Audience.VENDOR).__name__
        'VendorCouponReport'
    """
    if audience is not None:
        _check_audience(audience)
    rows = [row for row in REPORTS if row.report_type == report_type]
    if not rows:
        raise LookupError(f"no JSON Schema in Amazon's spec models the report type {report_type!r}")
    if len(rows) > 1:
        rows = [row for row in rows if row.audience == audience]
        if len(rows) != 1:
            choices = ", ".join(sorted(str(row.audience) for row in REPORTS if row.report_type == report_type))
            raise LookupError(f"the report type {report_type!r} has one schema per audience ({choices}): pass audience=")
    # Every report root is a model class (a test pins it for each row).
    return typing.cast("type[BaseModel]", rows[0].load())
