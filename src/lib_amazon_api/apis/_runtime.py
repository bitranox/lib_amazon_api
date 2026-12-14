"""Support code every generated API package imports: model bases, request building, decoding.

The generated ``models.py`` files subclass :class:`ResponseModel` (Amazon adds fields, so
unknown ones are kept, not refused; every field is optional, so an answer that leaves out a
field the model marks required still decodes) or :class:`RequestModel` (a misspelt field is
refused, a required one must be given). A ``ResponseModel`` that a request body carries too
is held to the same three rules there: it names the fields its model requires in
``required_in_requests__``, its enum fields in ``enums_in_requests__``, and whether its model
allows undeclared fields in ``extra_in_requests__``; :meth:`RequestBuilder.json_body` refuses a
body that leaves a required field out, carries an unknown field, or holds an enum value its enum
does not have.

The limits Amazon's model declares (item counts, unique items, lengths, number ranges and steps,
patterns) are checked on requests only, before anything is sent: every model a request can carry, request-only or shared,
names them per field in ``limits_in_requests__`` as :class:`Limits`, and the generated client
passes the limits of each path, query and header parameter to :class:`RequestBuilder`. A value
outside one raises :class:`~lib_amazon_api.domain.errors.RequestLimitError`. Answers are never
checked against them.
JSON names reach the Python names through ``validation_alias`` and ``serialization_alias``;
both bases validate by name too and dump by alias, so ``model_dump()`` without arguments gives
the wire form. :data:`OpenEnum` types an enum field of a response: a value Amazon added after
the model was generated stays a plain ``str`` instead of failing the whole response.
:data:`AmazonDatetime` types a date-time field of a response: besides ISO 8601 it reads the
``Mon Oct 28 18:49:32 UTC 2019`` form some of Amazon's answers use.

The generated ``client.py`` files build an :class:`~lib_amazon_api.application.operations.OperationRequest`
with :class:`RequestBuilder` and decode the answer with :func:`decode_model` or
:func:`decode_adapter`, which raise :class:`~lib_amazon_api.domain.errors.UnexpectedResponseError` for
an answer that does not fit (defined with the other errors and re-exported here).
"""

from __future__ import annotations

import json
import math
import re
import urllib.parse
import warnings
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from functools import cache
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, ClassVar, Self, TypeVar, cast

import pydantic_core
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, FieldSerializationInfo, JsonValue, TypeAdapter, ValidationError
from pydantic_core import PydanticKnownError, SchemaValidator, core_schema

from ..application.operations import OperationRequest, OperationSpec, RawResponse
from ..domain.errors import LimitKeyword, ParameterValueError, RequestLimitError, UnexpectedResponseError, problem_line

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence

    from pydantic import GetCoreSchemaHandler
    from pydantic_core import ErrorDetails, InitErrorDetails

__all__ = [
    "AmazonDatetime",
    "AmazonDecimal",
    "FiniteJsonValue",
    "Limits",
    "OpenEnum",
    "RequestBuilder",
    "RequestModel",
    "ResponseModel",
    "Scalar",
    "UnexpectedResponseError",
    "check_limits",
    "check_params",
    "check_request_body",
    "decode_adapter",
    "decode_exact_adapter",
    "decode_exact_model",
    "decode_model",
    "encode_scalar",
    "is_header_text",
    "pager_warned",
    "warn_deprecated",
]

_E = TypeVar("_E", bound=Enum)
_M = TypeVar("_M", bound=BaseModel)
_T = TypeVar("_T")

#: A value a path, query or header parameter accepts.
Scalar = str | int | float | bool | Enum | datetime | date

# JSON has no NaN or infinity: pydantic-core writes them as null, which Amazon reads as "absent"
# or "clear the value"; a query or path would carry the text nan or inf.
_NON_FINITE_PARAMETER = "a number parameter must be finite, not NaN or infinite"
_NAIVE_PARAMETER = "a datetime parameter needs a timezone (use an aware datetime, for example in UTC)"
# What an HTTP header value may hold as the library sends it: printable ASCII. A line break would
# start another header (h11 refuses it, as a connection failure that is then retried), and a
# non-ASCII letter fails the encoding with a bare UnicodeEncodeError.
_HEADER_TEXT = re.compile(r"[\x20-\x7e]*")

#: An enum-typed response field: a known value becomes the enum member, an unknown one stays text.
OpenEnum = Annotated[_E | str, Field(union_mode="left_to_right")]


# English names, whatever the machine's locale: strptime's %a and %b would read the locale's
# names ("Mo", "Okt" in German) and refuse Amazon's text on such a machine.
_MONTHS = {name: number for number, name in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), start=1)}
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # in date.weekday() order
# Java's Date.toString() in UTC, the form productFeesV0 answers carry: a two-digit day ("Oct 08").
# A single digit after one or two spaces ("Oct 8", C's asctime "Oct  8") is read too. Only the
# zone word UTC: another word would need a zone table, and is refused like any unreadable value.
_JAVA_DATE = re.compile(
    rf"(?P<weekday>{'|'.join(_WEEKDAYS)}) (?P<month>{'|'.join(_MONTHS)}) (?P<day>[0-9]{{2}}| ?[0-9])"
    r" (?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2}) UTC (?P<year>[0-9]{4})"
)


def _read_java_date(value: object) -> object:
    """Turn Amazon's ``Mon Oct 28 18:49:32 UTC 2019`` text into an aware UTC datetime; pass anything else on.

    A value of another shape goes on unchanged to the ISO 8601 parsing, which accepts or refuses it
    as for any datetime. Surrounding whitespace is no part of the form: ISO 8601 parsing refuses it too.

    Raises:
        ValueError: The text has the form but names no real time (``Feb 30``, hour 24), or its
            weekday contradicts its date: one of the two is wrong and nothing tells which. The
            message leaves the value out, as :class:`UnexpectedResponseError` leaves out inputs.
    """
    if not isinstance(value, str):
        return value
    found = _JAVA_DATE.fullmatch(value)
    if found is None:
        return value
    parts = {name: int(found[name]) for name in ("year", "day", "hour", "minute", "second")}
    try:
        moment = datetime(month=_MONTHS[found["month"]], tzinfo=UTC, **parts)
    except ValueError:
        raise ValueError("a date-time in Amazon's 'Mon Oct 28 18:49:32 UTC 2019' form that names no real time") from None
    if _WEEKDAYS[moment.weekday()] != found["weekday"]:
        raise ValueError("a date-time in Amazon's 'Mon Oct 28 18:49:32 UTC 2019' form whose weekday contradicts its date")
    return moment


#: A date-time field of a response: ISO 8601 as for any datetime, or Amazon's
#: ``Mon Oct 28 18:49:32 UTC 2019`` form, read as an aware UTC datetime. A dump writes ISO 8601.
AmazonDatetime = Annotated[datetime, BeforeValidator(_read_java_date)]


# The largest finite double is about 1.8e308, so no JSON number a double reads back is larger; and
# turning a decimal with a larger exponent into an int costs time and memory that grow with the
# exponent (seconds and megabytes for 1e1000000), so such a value is refused before int() runs.
_LARGEST_EXPONENT = 308
_UNWRITABLE_DECIMAL = "cannot be written exactly as a JSON number (this library writes at most 15 significant digits, within the range of a double)"
_NON_FINITE_DECIMAL = "must be a finite number, not NaN or infinite (JSON has no such number)"


def _json_number(value: Decimal) -> int | float:
    """The JSON number a decimal is written as: an int when it has no fraction, else a float.

    Only for a value :func:`_unwritable` passes: past a double's range, ``int()`` would build an
    integer of as many digits as the exponent says.

    Examples:
        >>> _json_number(Decimal("0.30")), _json_number(Decimal("12"))
        (0.3, 12)
    """
    return int(value) if value == value.to_integral_value() else float(value)


def _unwritable(value: Decimal) -> str | None:
    """Say why :func:`_json_number` cannot write ``value`` unchanged, or None when it can.

    A float holds every decimal of up to 15 significant digits and is written in its shortest form,
    so such a value goes out digit for digit; so does a whole number, as an int. Anything else would
    go out changed: NaN or infinity as ``null``, more digits rounded. The cost does not grow with the
    exponent: a value past a double's range is refused before ``int()`` would build it.

    Examples:
        >>> _unwritable(Decimal("0.30")) is None, _unwritable(Decimal("1E+30")) is None
        (True, True)
        >>> _unwritable(Decimal("1234567890.123456789"))
        'cannot be written exactly as a JSON number (this library writes at most 15 significant digits, within the range of a double)'
    """
    if not value.is_finite():
        return _NON_FINITE_DECIMAL
    if value.adjusted() > _LARGEST_EXPONENT or Decimal(repr(_json_number(value))) != value:
        return _UNWRITABLE_DECIMAL
    return None


class _JsonNumber(float):
    """A JSON number with a fraction or an exponent as :func:`decode_exact_model` reads it.

    It is the float :func:`decode_model` reads (infinite past a double's range), so every field and
    every undeclared member treats it as that reader's float, and it keeps the literal's text, from
    which an :data:`AmazonDecimal` field takes every digit.
    """

    __slots__ = ("text",)
    text: str

    def __new__(cls, text: str) -> Self:
        """Read the literal ``text`` (``0.1``, ``1e-5``) as a float that keeps the text."""
        number = super().__new__(cls, text)
        number.text = text
        return number


def _exact_amount(value: object) -> object:
    """Hand the decimal validator an amount :func:`decode_exact_model` read as its own text; pass anything else on.

    A literal past a double's range stays the infinite float, which the validator refuses as it
    refuses :func:`decode_model`'s reading of it, so a hostile exponent never becomes a decimal here.
    """
    if isinstance(value, _JsonNumber) and math.isfinite(value):
        return Decimal(value.text)
    return value


def _written(value: Decimal, *, where: str) -> int | float:
    """Return the JSON number for an amount; refuse one it would change, naming ``where``."""
    reason = _unwritable(value)
    if reason is not None:
        raise ValueError(f"{where} {reason}")
    return _json_number(value)


def _field_amount_json(model: object, value: Decimal, info: FieldSerializationInfo) -> int | float:
    return _written(value, where=f"{type(model).__name__}.{info.field_name}")


def _amount_json(value: Decimal) -> int | float:
    return _written(value, where="the amount")


class _Amount:
    """How pydantic reads and writes an :data:`AmazonDecimal`: a decimal from the literal's text, out as a JSON number."""

    def __get_pydantic_core_schema__(self, source: object, handler: GetCoreSchemaHandler) -> core_schema.CoreSchema:
        del source
        if handler.field_name is None:
            # Outside a model (a TypeAdapter) no field is there to name, and a field serializer would fail.
            written = core_schema.plain_serializer_function_ser_schema(_amount_json, when_used="json")
        else:
            # A field serializer is told the model and the field, which a refusal names.
            written = core_schema.plain_serializer_function_ser_schema(_field_amount_json, is_field_serializer=True, info_arg=True, when_used="json")
        return core_schema.no_info_before_validator_function(_exact_amount, core_schema.decimal_schema(allow_inf_nan=False, serialization=written))


#: A decimal number of Amazon's models (``BigDecimal``: amounts, rates). An answer
#: holding one is read with :func:`decode_exact_model` or :func:`decode_exact_adapter`, which keep
#: every digit. A dump writes it as a JSON number, not as the text pydantic writes for a ``Decimal``,
#: and refuses one that a JSON number would carry changed (more than 15 significant digits, or past a
#: double's range) rather than round it; ``model_dump()`` in Python keeps it whole.
AmazonDecimal = Annotated[Decimal, _Amount()]


def _finite(value: object) -> object:
    """Refuse a JSON value holding NaN or an infinity anywhere inside it; a dump would write ``null``.

    pydantic reads ``NaN``, ``Infinity`` and a number past a double's range (``1e400``) as such a
    float wherever the model takes any JSON value. Run before the JSON value is validated, so the
    refusal names the member, whichever reader read it. A loop, not recursion: the depth is the answer's.
    """
    pending: list[object] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, float) and not math.isfinite(item):
            raise PydanticKnownError("finite_number")
        if isinstance(item, dict):
            pending.extend(cast("dict[object, object]", item).values())
        elif isinstance(item, list):
            pending.extend(cast("list[object]", item))
    return value


#: Any JSON value except NaN and infinity: what a free-form field and an undeclared member of a
#: response hold. A non-finite number inside it is refused as a float field refuses one.
FiniteJsonValue = Annotated[JsonValue, BeforeValidator(_finite)]


@dataclass(frozen=True, slots=True)
class Limits:
    r"""The limits Amazon's model declares for one request value.

    Each keyword applies to the kind of value it is defined for (JSON Schema): the item counts and
    ``uniqueItems`` to a list, the lengths and the pattern to a string, the bounds and the step to
    a number (not a bool), ``minProperties`` to a map (a JSON object). A value of another kind is not checked against them; its type is the
    type checker's business.

    Attributes:
        min_items: ``minItems``: the fewest items a list may hold.
        max_items: ``maxItems``: the most items a list may hold.
        unique_items: ``uniqueItems``: no two items of the list may be equal. Scalars compare by
            value (``1`` and ``1.0`` are equal, ``True`` and ``1`` are not, as in JSON); models,
            dicts and lists by their JSON form as the request body sends it (by alias, unset
            fields left out), with the keys of every object sorted.
        min_length: ``minLength``: the fewest characters (code points) a string may hold.
        max_length: ``maxLength``: the most characters (code points) a string may hold.
        minimum: ``minimum``: the lowest number allowed.
        maximum: ``maximum``: the highest number allowed.
        exclusive_minimum: ``exclusiveMinimum``: the number must be above ``minimum``.
        exclusive_maximum: ``exclusiveMaximum``: the number must be below ``maximum``.
        multiple_of: ``multipleOf``: the number must be a whole multiple of it, compared as
            written in decimal (``0.3`` is a multiple of ``0.1``); ``0`` is a multiple of every
            step, and infinity or NaN of none.
        pattern: ``pattern``: a regular expression the string must contain a match of (JSON
            Schema semantics: not anchored unless the pattern says so). It runs in pydantic-core's
            regex engine (Rust's ``regex`` crate): ``\d``, ``\w`` and ``\s`` are Unicode-aware,
            ``\p{L}`` is supported, ``$`` matches only at the very end, and there is no look-around
            or backreference (the generator refuses a model whose request pattern does not compile).
        min_properties: ``minProperties``: the fewest entries a map may hold (JSON Schema
            documents only; no Swagger model declares it).
        lengths_count_items: The model writes ``min_items`` and ``max_items`` as ``minLength`` and
            ``maxLength`` on the list (JSON Schema gives those no meaning on an array; Amazon's
            messaging model limits attachment lists that way), so a refusal names the keyword
            the model writes.
        items: The limits of each item of a list.

    Examples:
        >>> check_limits(["A", "B"], limits=Limits(max_items=1), operation="getItems", field="'ids'")
        Traceback (most recent call last):
        ...
        lib_amazon_api.domain.errors.RequestLimitError: getItems: 'ids' must hold at most 1 item (maxItems 1 in the model)
        >>> check_limits([], limits=Limits(min_items=1, lengths_count_items=True), operation="op", field="M.attachments")
        Traceback (most recent call last):
        ...
        lib_amazon_api.domain.errors.RequestLimitError: op: M.attachments must hold at least 1 item (minLength 1 in the model)
    """

    min_items: int | None = None
    max_items: int | None = None
    unique_items: bool = False
    min_length: int | None = None
    max_length: int | None = None
    minimum: float | None = None
    maximum: float | None = None
    exclusive_minimum: bool = False
    exclusive_maximum: bool = False
    multiple_of: float | None = None
    pattern: str | None = None
    min_properties: int | None = None
    lengths_count_items: bool = False
    items: Limits | None = None


@dataclass(frozen=True, slots=True)
class _Breach:
    """Which limit a value breaks: the keyword and bound, what the value must do, and where inside the value."""

    keyword: LimitKeyword
    bound: bool | float | str
    requirement: str
    inside: str = ""


@cache
def _pattern(pattern: str) -> SchemaValidator:
    # Compiled once per pattern and process, on first use rather than at import: most of a
    # package's patterns never meet a value.
    return SchemaValidator(core_schema.str_schema(pattern=pattern))


def _count(number: int, unit: str) -> str:
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"


def _item_key(item: object) -> object:
    """Return what decides whether two list items are equal under ``uniqueItems`` (JSON equality).

    A bool is kept apart from the numbers (Python counts ``True == 1``, JSON does not); another
    scalar is its own key; a model, dict or list is its JSON form with sorted keys, built from
    the same dump the request body is.
    """
    if isinstance(item, bool):
        return (bool, item)
    if isinstance(item, (BaseModel, dict, list, tuple)):
        try:
            dumped = pydantic_core.to_jsonable_python(item, by_alias=True, exclude_none=True)
        except pydantic_core.PydanticSerializationError:
            # An amount the dump refuses: the item equals no other, and the body check refuses it where it stands.
            return (object, id(cast("object", item)))
        return (dict, json.dumps(dumped, sort_keys=True, separators=(",", ":")))
    return item


def _repeated_item(items: Sequence[object]) -> tuple[int, int] | None:
    """Return the index of the first item equal to an earlier one, and that earlier one's, or None.

    One pass with a dict of the keys seen so far: time grows with the list, not with its square.
    """
    seen: dict[object, int] = {}
    for index, item in enumerate(items):
        first = seen.setdefault(_item_key(item), index)
        if first != index:
            return index, first
    return None


def _is_multiple(number: float, step: float) -> bool:
    """Tell whether ``number`` is a whole multiple of ``step``, as written in decimal (``0.3`` counts for ``0.1``).

    Exact fractions of the decimal text, not float division (``0.3 % 0.1`` is not 0) and not
    ``Decimal``, whose remainder refuses a quotient longer than its precision (``1e300 % 5``).
    """
    if not math.isfinite(number):
        return False
    return _decimal_fraction(number) % _decimal_fraction(step) == 0


def _decimal_fraction(number: float) -> Fraction:
    # An int (an IntEnum member too) exactly; a float as the shortest decimal that reads back as it.
    return Fraction(int(number)) if isinstance(number, int) else Fraction(repr(float(number)))


def _sequence_breach(items: Sequence[object], limits: Limits) -> _Breach | None:
    low, high = (LimitKeyword.MIN_LENGTH, LimitKeyword.MAX_LENGTH) if limits.lengths_count_items else (LimitKeyword.MIN_ITEMS, LimitKeyword.MAX_ITEMS)
    if limits.min_items is not None and len(items) < limits.min_items:
        return _Breach(low, limits.min_items, f"hold at least {_count(limits.min_items, 'item')}")
    if limits.max_items is not None and len(items) > limits.max_items:
        return _Breach(high, limits.max_items, f"hold at most {_count(limits.max_items, 'item')}")
    repeated = _repeated_item(items) if limits.unique_items else None
    if repeated is not None:
        index, first = repeated
        return _Breach(LimitKeyword.UNIQUE_ITEMS, bound=True, requirement=f"differ from item [{first}]", inside=f"[{index}]")
    if limits.items is None:
        return None
    for index, item in enumerate(items):
        breach = _breach(item, limits.items)
        if breach is not None:
            return _Breach(breach.keyword, breach.bound, breach.requirement, f"[{index}]{breach.inside}")
    return None


def _string_breach(text: str, limits: Limits) -> _Breach | None:
    if limits.min_length is not None and len(text) < limits.min_length:
        return _Breach(LimitKeyword.MIN_LENGTH, limits.min_length, f"be at least {_count(limits.min_length, 'character')} long")
    if limits.max_length is not None and len(text) > limits.max_length:
        return _Breach(LimitKeyword.MAX_LENGTH, limits.max_length, f"be at most {_count(limits.max_length, 'character')} long")
    if limits.pattern is not None and not _pattern(limits.pattern).isinstance_python(text):
        return _Breach(LimitKeyword.PATTERN, limits.pattern, f"match the pattern {limits.pattern!r}")
    return None


def _number_breach(number: float, limits: Limits) -> _Breach | None:
    breach = _lower_bound_breach(number, limits) or _upper_bound_breach(number, limits)
    if breach is not None:
        return breach
    step = limits.multiple_of
    if step is not None and not _is_multiple(number, step):
        return _Breach(LimitKeyword.MULTIPLE_OF, step, f"be a multiple of {step}")
    return None


def _lower_bound_breach(number: float, limits: Limits) -> _Breach | None:
    low = limits.minimum
    if low is None:
        return None
    if limits.exclusive_minimum:
        return _Breach(LimitKeyword.EXCLUSIVE_MINIMUM, low, f"be more than {low}") if number <= low else None
    return _Breach(LimitKeyword.MINIMUM, low, f"be at least {low}") if number < low else None


def _upper_bound_breach(number: float, limits: Limits) -> _Breach | None:
    high = limits.maximum
    if high is None:
        return None
    if limits.exclusive_maximum:
        return _Breach(LimitKeyword.EXCLUSIVE_MAXIMUM, high, f"be less than {high}") if number >= high else None
    return _Breach(LimitKeyword.MAXIMUM, high, f"be at most {high}") if number > high else None


def _mapping_breach(entries: Mapping[object, object], limits: Limits) -> _Breach | None:
    if limits.min_properties is not None and len(entries) < limits.min_properties:
        entries_text = "1 entry" if limits.min_properties == 1 else f"{limits.min_properties} entries"
        return _Breach(LimitKeyword.MIN_PROPERTIES, limits.min_properties, f"hold at least {entries_text}")
    return None


def _breach(value: object, limits: Limits) -> _Breach | None:
    """Return the first limit ``value`` breaks, or None; a value of a kind no keyword applies to breaks none."""
    if isinstance(value, Mapping):
        return _mapping_breach(cast("Mapping[object, object]", value), limits)
    if isinstance(value, (list, tuple)):
        return _sequence_breach(cast("Sequence[object]", value), limits)
    if isinstance(value, str):
        return _string_breach(value, limits)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _number_breach(value, limits)
    return None


def _limit_error(breach: _Breach, *, operation: str, field: str) -> RequestLimitError:
    return RequestLimitError(operation=operation, field=field + breach.inside, keyword=breach.keyword, bound=breach.bound, requirement=breach.requirement)


def check_limits(value: object, *, limits: Limits | None, operation: str, field: str) -> None:
    """Refuse a request value outside the limits the model declares for it.

    Args:
        value: The value as the caller gave it (None is never checked: it is not sent).
        limits: Its limits, or None when the model declares none.
        operation: The operation id, for the message.
        field: The parameter or field, for the message.

    Raises:
        RequestLimitError: The value breaks one of the limits; the message names the limit, not the value.

    Examples:
        >>> check_limits("abc", limits=Limits(max_length=5, pattern="^[a-z]+$"), operation="op", field="'name'")
        >>> check_limits("ab1", limits=Limits(pattern="^[a-z]+$"), operation="op", field="'name'")
        Traceback (most recent call last):
        ...
        lib_amazon_api.domain.errors.RequestLimitError: op: 'name' must match the pattern '^[a-z]+$' (pattern ^[a-z]+$ in the model)
        >>> check_limits({}, limits=Limits(min_properties=1), operation="op", field="'attributes'")
        Traceback (most recent call last):
        ...
        lib_amazon_api.domain.errors.RequestLimitError: op: 'attributes' must hold at least 1 entry (minProperties 1 in the model)
    """
    if limits is None or value is None:
        return
    breach = _breach(value, limits)
    if breach is not None:
        raise _limit_error(breach, operation=operation, field=field)


class ResponseModel(BaseModel):
    """Base of every generated model that a response can carry; keeps unknown fields.

    Attributes:
        required_in_requests__: The Python names of the fields the model marks required. An
            answer may leave them out; a request body may not (see :meth:`RequestBuilder.json_body`).
        enums_in_requests__: Each enum-typed field (a value, or a list or map of values) with its
            enum. An answer may hold a value the enum lacks; a request body may not.
        extra_in_requests__: The model allows fields it does not declare. When False, an answer
            may still carry them (kept in ``model_extra``); a request body may not.
        limits_in_requests__: The limits the model declares, by field (set only on a model a
            request can carry). An answer is not checked against them; a request body is.
    """

    required_in_requests__: ClassVar[frozenset[str]] = frozenset()
    enums_in_requests__: ClassVar[Mapping[str, type[Enum]]] = MappingProxyType({})
    extra_in_requests__: ClassVar[bool] = False
    limits_in_requests__: ClassVar[Mapping[str, Limits]] = MappingProxyType({})
    if not TYPE_CHECKING:
        # Undeclared fields refuse NaN and infinity as declared float fields do, whichever reader
        # read them. pydantic takes the type of undeclared fields from this annotation, which must
        # be a plain dict; a type checker keeps BaseModel's own declaration (the same dict, or None).
        __pydantic_extra__: dict[str, FiniteJsonValue] = Field(init=False)

    model_config = ConfigDict(
        extra="allow",
        frozen=True,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        use_attribute_docstrings=True,
        allow_inf_nan=False,
    )


class RequestModel(BaseModel):
    """Base of every generated model that only requests carry; refuses unknown fields.

    Attributes:
        limits_in_requests__: The limits the model declares, by field. They are checked when a
            request body carrying the model is set (:meth:`RequestBuilder.json_body`), not when the
            model is built.
    """

    limits_in_requests__: ClassVar[Mapping[str, Limits]] = MappingProxyType({})

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        use_attribute_docstrings=True,
        allow_inf_nan=False,
    )


def encode_scalar(value: Scalar) -> str:
    """Return the text form of a parameter value.

    Args:
        value: The value; a datetime must carry a timezone, a float must be finite.

    Returns:
        ``true``/``false`` for a bool, the value of an enum member, ISO 8601 for dates and times,
        ``str()`` otherwise.

    Raises:
        ParameterValueError: A naive datetime, which would be sent with an unknown offset, or a
            float that is NaN or infinite, which would be sent as the text ``nan`` or ``inf``.

    Examples:
        >>> encode_scalar(True), encode_scalar(5), encode_scalar(date(2026, 1, 2))
        ('true', '5', '2026-01-02')
        >>> encode_scalar(float("nan"))
        Traceback (most recent call last):
        ...
        lib_amazon_api.domain.errors.ParameterValueError: a number parameter must be finite, not NaN or infinite
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ParameterValueError(_NAIVE_PARAMETER)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        raise ParameterValueError(_NON_FINITE_PARAMETER)
    return str(value)


def is_header_text(text: str) -> bool:
    """Tell whether ``text`` can be sent as an HTTP header value: printable ASCII only.

    Examples:
        >>> is_header_text("de-DE"), is_header_text("a\\r\\nx-evil: 1"), is_header_text("M\\u00fcller")
        (True, False, False)
    """
    return _HEADER_TEXT.fullmatch(text) is not None


def _encode_sequence(name: str, values: Sequence[Scalar]) -> list[str]:
    # A str is a Sequence[str] too; joining its characters would send a different value.
    if isinstance(values, (str, bytes)):
        raise TypeError(f"parameter {name!r} takes a sequence of values, not a single string")
    return [encode_scalar(item) for item in values]


def _outside_enum(value: object, enum: type[Enum]) -> object | None:
    """Return the first value in ``value`` (a value, or a list or map of values) that is no member of ``enum``."""
    if value is None or isinstance(value, enum):
        return None
    if isinstance(value, list):
        items: Iterable[object] = cast("list[object]", value)
    elif isinstance(value, dict):
        items = cast("dict[object, object]", value).values()
    else:
        return value
    return next((found for found in (_outside_enum(item, enum) for item in items) if found is not None), None)


def _request_refusal(model: ResponseModel) -> str | None:
    """Say why ``model`` cannot go into a request body as it is: a required field left out, an unknown field, an enum value its enum lacks."""
    kind = type(model)
    missing = sorted(name for name in kind.required_in_requests__ if getattr(model, name) is None)
    if missing:
        return f"{kind.__name__}.{missing[0]} is required in a request body"
    unknown = [] if kind.extra_in_requests__ else sorted(model.model_extra or {})
    if unknown:
        return f"{kind.__name__}.{unknown[0]} is an unknown field in a request body"
    for name, enum in kind.enums_in_requests__.items():
        outside = _outside_enum(getattr(model, name), enum)
        if outside is not None:
            return f"{kind.__name__}.{name}: {outside!r} is not a value of {enum.__name__} in a request body"
    return None


def _field_breach(model: RequestModel | ResponseModel) -> tuple[str, _Breach] | None:
    """Return the first field of ``model`` whose value breaks a limit its model declares, as (``<Model>.<field>``, breach)."""
    kind = type(model)
    for name, limits in kind.limits_in_requests__.items():
        value = getattr(model, name)
        breach = None if value is None else _breach(value, limits)
        if breach is not None:
            return f"{kind.__name__}.{name}", breach
    return None


def _check_request_model(model: RequestModel | ResponseModel, breaches: list[tuple[str, _Breach]]) -> None:
    """Refuse a response model that breaks one of the three rules; note the first field outside its limits."""
    if isinstance(model, ResponseModel):
        refusal = _request_refusal(model)
        if refusal is not None:
            raise TypeError(refusal)
    if not breaches:
        found = _field_breach(model)
        if found is not None:
            breaches.append(found)


def _unsendable(value: object) -> str | None:
    """Say why a scalar in a request body cannot be sent as it is, or None.

    The same two values a parameter refuses (:func:`encode_scalar`): a datetime without a timezone
    would be sent with an unknown offset, and Amazon would read it in a zone of its own choosing.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return "must be a finite number, not NaN or infinite (JSON has no such number; it would be sent as null)"
    if isinstance(value, Decimal):
        return _unwritable(value)
    if isinstance(value, datetime) and value.tzinfo is None:
        return "needs a timezone (use an aware datetime, for example in UTC)"
    return None


def _check_request_body(value: object, breaches: list[tuple[str, _Breach]], *, where: str, operation: str) -> None:
    """Refuse a body in which a response model breaks a rule a request model enforces, at any depth.

    A field outside its limits does not stop the walk: the first one is added to ``breaches`` and
    the walk goes on, so a body that also breaks one of the three rules is refused for that, with
    the ``TypeError`` such a body raised before limits were checked. A value that cannot be sent
    at all (:func:`_unsendable`) is refused at once, named by ``where``.
    """
    problem = _unsendable(value)
    if problem is not None:
        raise ParameterValueError(f"{operation}: {where} {problem}")
    if isinstance(value, (RequestModel, ResponseModel)):
        _check_request_model(value, breaches)
    for child, child_where in _children(value, where=where):
        _check_request_body(child, breaches, where=child_where, operation=operation)


def _children(value: object, *, where: str) -> Sequence[tuple[object, str]]:
    """Return each value directly inside ``value`` with the name a message gives it.

    A model's fields in declaration order (``<Model>.<field>``), a list's items by index
    (``<where>[2]``), a dict's values in insertion order (``<where>['key']``); a scalar has none.
    A list rather than a generator: most values of a body are scalars, and an empty tuple costs
    them less than a generator would on this path, which runs once per value of every feed message.
    """
    if isinstance(value, BaseModel):
        model = type(value)
        return [(getattr(value, name), f"{model.__name__}.{name}") for name in model.model_fields]
    if isinstance(value, (list, tuple)):
        return [(item, f"{where}[{index}]") for index, item in enumerate(cast("Sequence[object]", value))]
    if isinstance(value, dict):
        return [(item, f"{where}[{key!r}]") for key, item in cast("Mapping[object, object]", value).items()]
    return ()


def check_request_body(value: object, *, operation: str, limits: Limits | None = None) -> None:
    """Refuse a request body that breaks a rule of a model in it, before it is sent.

    Building a request model already enforces its fields, types and enums; its limits (item
    counts, lengths, bounds, patterns) are checked here, for every model at any depth, as is
    every rule a response model in the body must follow to be sent.

    Args:
        value: A request model, a list of them, or another JSON-serialisable value.
        operation: The operation (or document) the body is for, named in the message.
        limits: The limits the model declares for the body itself (a list body's item count),
            or None.

    Raises:
        TypeError: A response model in the body leaves out a field its model requires, carries
            a field its model does not declare (unless the model allows undeclared fields), or
            holds a value its enum does not have; the message names the field as ``<Model>.<field>``.
        RequestLimitError: The body, or a field of a model in it, is outside the limits its
            model declares; the message names the field as ``<Model>.<field>`` (``body`` for the
            body itself), never the value.
        ParameterValueError: A number in the body is NaN or infinite, or a datetime has no
            timezone; the message names where.

    Examples:
        >>> check_request_body([], operation="op", limits=Limits(min_items=1))
        Traceback (most recent call last):
        ...
        lib_amazon_api.domain.errors.RequestLimitError: op: body must hold at least 1 item (minItems 1 in the model)
    """
    breaches: list[tuple[str, _Breach]] = []
    top = None if limits is None else _breach(value, limits)
    if top is not None:
        breaches.append(("body", top))
    _check_request_body(value, breaches, where="body", operation=operation)
    if breaches:
        field, breach = breaches[0]
        raise _limit_error(breach, operation=operation, field=field)


# Set while a pager calls its deprecated operation: the pager has warned its own caller already.
_PAGER_WARNED: ContextVar[bool] = ContextVar("lib_amazon_api_pager_warned", default=False)


def warn_deprecated(operation_id: str) -> None:
    """Warn the caller of a generated method or pager that ``operation_id`` is deprecated in the model.

    The warning points at the line that called the method, or that advanced the pager, so Python's
    default filters show it in a script's own code. A method called by a pager stays quiet: the
    pager warned at its first step.

    Args:
        operation_id: Amazon's operation id.

    Examples:
        >>> import warnings
        >>> with warnings.catch_warnings(record=True) as caught:
        ...     warnings.simplefilter("always")
        ...     warn_deprecated("getOrders")
        ...     with pager_warned():
        ...         warn_deprecated("getOrders")
        >>> [str(item.message) for item in caught]
        ['getOrders is deprecated in the model']
    """
    if not _PAGER_WARNED.get():
        # 1 is this line, 2 the generated method (or pager), 3 the code that called it.
        warnings.warn(f"{operation_id} is deprecated in the model", DeprecationWarning, stacklevel=3)


@contextmanager
def pager_warned() -> Generator[None]:
    """Keep :func:`warn_deprecated` quiet in this context: a pager runs its operation inside it."""
    token = _PAGER_WARNED.set(True)
    try:
        yield
    finally:
        _PAGER_WARNED.reset(token)


class RequestBuilder:
    """Collects the encoded parts of one operation call.

    Examples:
        >>> from http import HTTPMethod
        >>> from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource
        >>> spec = OperationSpec(api="a", operation_id="getItem", method=HTTPMethod.GET, path="/items/{asin}",
        ...                      rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL))
        >>> builder = RequestBuilder(spec)
        >>> builder.path("asin", value="B0 1/2")
        >>> builder.query_csv("marketplaceIds", values=["A", "B"])
        >>> builder.query("pageSize", value=None)
        >>> request = builder.build()
        >>> request.path, request.query
        ('/items/B0%201%2F2', (('marketplaceIds', 'A,B'),))
    """

    def __init__(self, spec: OperationSpec) -> None:
        """Start a call of ``spec``.

        Args:
            spec: The operation.
        """
        self._spec = spec
        self._path = spec.path
        self._query: list[tuple[str, str]] = []
        self._headers: dict[str, str] = {}
        self._body: bytes | None = None

    def path(self, name: str, *, value: Scalar, limits: Limits | None = None) -> None:
        """Fill the ``{name}`` placeholder, escaping every reserved character (``/`` included).

        Args:
            name: The placeholder name as the model spells it.
            value: The value.
            limits: The limits the model declares for it, or None.

        Raises:
            ParameterValueError: The value is empty, ``.`` or ``..``: those pass the escaping
                unchanged, and the URL would then name another resource (``/orders/v0/orders/..``
                is ``/orders/v0``).
            RequestLimitError: The value is outside ``limits``.
            ValueError: The path has no such placeholder.
        """
        text = encode_scalar(value)
        if text in {"", ".", ".."}:
            raise ParameterValueError(f"{self._spec.operation_id}: {name!r} must not be empty, '.' or '..', which would name another resource")
        self._check(name, value, limits)
        self._fill(name, urllib.parse.quote(text, safe=""))

    def _check(self, name: str, value: object, limits: Limits | None) -> None:
        check_limits(value, limits=limits, operation=self._spec.operation_id, field=repr(name))

    def greedy_path(self, name: str, *, value: str, limits: Limits | None = None) -> None:
        """Fill a placeholder whose value is itself a path (``x-amazon-spds-greedy-path-parameter``).

        The slashes between segments are kept and every other reserved character is escaped. A
        leading slash is dropped: the template already ends in one, and Amazon's own example
        (``/uploads/2020-11-01/uploadDestinations/messaging/v1/...``) has no double slash.

        Args:
            name: The placeholder name as the model spells it.
            value: The path, for example ``aplus/2020-11-01/contentDocuments``.
            limits: The limits the model declares for it, or None.

        Raises:
            ParameterValueError: An empty, ``.`` or ``..`` segment, which would change which
                resource the request names.
            RequestLimitError: The value is outside ``limits``.
            ValueError: The path has no such placeholder.

        Examples:
            >>> from http import HTTPMethod
            >>> from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource
            >>> spec = OperationSpec(api="u", operation_id="createUpload", method=HTTPMethod.POST, path="/uploads/{resource}",
            ...                      rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL))
            >>> builder = RequestBuilder(spec)
            >>> builder.greedy_path("resource", value="/messaging/v1/orders/123-4 5/messages")
            >>> builder.build().path
            '/uploads/messaging/v1/orders/123-4%205/messages'
        """
        segments = value.removeprefix("/").split("/")
        if any(segment in {"", ".", ".."} for segment in segments):
            raise ParameterValueError(f"{self._spec.operation_id}: {name!r} must be a path without empty, '.' or '..' segments")
        self._check(name, value, limits)
        self._fill(name, "/".join(urllib.parse.quote(segment, safe="") for segment in segments))

    def _fill(self, name: str, encoded: str) -> None:
        placeholder = "{" + name + "}"
        if placeholder not in self._path:
            raise ValueError(f"{self._spec.operation_id} has no path parameter {name!r}")
        self._path = self._path.replace(placeholder, encoded)

    def query(self, name: str, *, value: Scalar | None, limits: Limits | None = None) -> None:
        """Add a query parameter; None leaves it out.

        Args:
            name: The wire name.
            value: The value, or None.
            limits: The limits the model declares for it, or None.

        Raises:
            RequestLimitError: The value is outside ``limits``.
        """
        if value is not None:
            text = encode_scalar(value)
            self._check(name, value, limits)
            self._query.append((name, text))

    def query_csv(self, name: str, *, values: Sequence[Scalar] | None, limits: Limits | None = None) -> None:
        """Add an array parameter as one comma-separated value (``collectionFormat: csv``).

        Args:
            name: The wire name.
            values: The values, or None.
            limits: The limits the model declares for the list (``maxItems`` counts the values,
                not the characters of the joined text), or None.

        Raises:
            ParameterValueError: A value holds a comma: the joined text would then name other
                values than the ones given (``["1,2"]`` would be read as ``1`` and ``2``).
            RequestLimitError: The list is outside ``limits``.
        """
        if values is None:
            return
        texts = _encode_sequence(name, values)
        # An empty value is sent: it changes no other value, Amazon refuses it, and the sandbox's
        # own error examples rely on it (searchCatalogItems sends marketplaceIds="").
        for text in texts:
            if "," in text:
                raise ParameterValueError(f"{self._spec.operation_id}: {name!r} values must not hold a comma, got {text!r}")
        self._check(name, values, limits)
        self._query.append((name, ",".join(texts)))

    def query_multi(self, name: str, *, values: Sequence[Scalar] | None, limits: Limits | None = None) -> None:
        """Add an array parameter as one repeated parameter per value (``collectionFormat: multi``).

        Args:
            name: The wire name.
            values: The values, or None.
            limits: The limits the model declares for the list, or None.

        Raises:
            RequestLimitError: The list is outside ``limits``.
        """
        if values is not None:
            texts = _encode_sequence(name, values)
            self._check(name, values, limits)
            self._query.extend((name, text) for text in texts)

    def header(self, name: str, *, value: Scalar | None, limits: Limits | None = None) -> None:
        """Add a header parameter; None leaves it out.

        Args:
            name: The header name.
            value: The value, or None.
            limits: The limits the model declares for it, or None.

        Raises:
            ParameterValueError: The value holds a character other than printable ASCII (a line
                break, a control character, a non-ASCII letter); the message leaves the value out.
            RequestLimitError: The value is outside ``limits``.
        """
        if value is not None:
            text = encode_scalar(value)
            if not is_header_text(text):
                raise ParameterValueError(f"{self._spec.operation_id}: header {name!r} must be printable ASCII, without line breaks or control characters")
            self._check(name, value, limits)
            self._headers[name] = text

    def json_body(self, value: object, *, limits: Limits | None = None) -> None:
        """Set the JSON body: models dump by alias and leave unset (None) fields out.

        Args:
            value: A request model, a list of them, or another JSON-serialisable value.
            limits: The limits the model declares for the body itself (a list body's item count),
                or None. Each model in the body brings its fields' limits along.

        Raises:
            TypeError: A response model in the body (one requests and answers share) leaves out
                a field its model requires, carries a field its model does not declare (unless
                the model allows undeclared fields), or holds a value its enum does not have; the
                message names the field as ``<Model>.<field>``.
            RequestLimitError: The body, or a field of a model in it, is outside the limits its
                model declares; the message names the field as ``<Model>.<field>`` (``body`` for
                the body itself).
            ParameterValueError: A number in the body is NaN or infinite, or a datetime has no timezone.
        """
        check_request_body(value, operation=self._spec.operation_id, limits=limits)
        self._body = pydantic_core.to_json(value, by_alias=True, exclude_none=True)

    def build(self) -> OperationRequest:
        """Return the finished request.

        Returns:
            The request.

        Raises:
            ValueError: A path placeholder was left unfilled.
        """
        if "{" in self._path:
            raise ValueError(f"{self._spec.operation_id}: path parameter missing in {self._path!r}")
        return OperationRequest(spec=self._spec, path=self._path, query=tuple(self._query), headers=dict(self._headers), body=self._body)


def check_params(method: str, *, params: Mapping[str, object], allowed: frozenset[str], required: frozenset[str]) -> None:
    """Refuse unknown and missing keyword arguments, as a plain signature would.

    The generated methods take ``**params`` typed by a ``TypedDict``: a type checker sees every
    name, but nothing checks them at run time without this.

    Args:
        method: The method name, for the message.
        params: The keyword arguments received.
        allowed: Every accepted name.
        required: The names that must be present.

    Raises:
        TypeError: An unknown name, or a required one missing.

    Examples:
        >>> check_params("get_item", params={"asin": "B0"}, allowed=frozenset({"asin"}), required=frozenset({"asin"}))
        >>> check_params("get_item", params={"asn": "B0"}, allowed=frozenset({"asin"}), required=frozenset())
        Traceback (most recent call last):
        ...
        TypeError: get_item() got an unexpected keyword argument 'asn'
    """
    unknown = sorted(set(params) - allowed)
    if unknown:
        raise TypeError(f"{method}() got an unexpected keyword argument {unknown[0]!r}")
    missing = sorted(required - set(params))
    if missing:
        raise TypeError(f"{method}() missing required keyword argument {missing[0]!r}")


def worded_for_json(error: ValidationError) -> list[tuple[tuple[int | str, ...], str]]:
    """Return each problem of ``error`` as (where, what), worded as pydantic words it for JSON input.

    pydantic words a few problems by the input it validated: a Python value is not "a valid list"
    or "a valid dictionary", a JSON text is not "a valid array" or "an object". A reader that
    parses the JSON first and validates the Python value (:func:`decode_exact_model`, the row by
    row document reader) words its refusals with this as a reader that validates the text does. A
    problem pydantic cannot word again (a custom error type) keeps its words.

    Examples:
        >>> try:
        ...     TypeAdapter(list[int]).validate_python("x")
        ... except ValidationError as exc:
        ...     print(exc.errors()[0]["msg"], "/", worded_for_json(exc)[0][1])
        Input should be a valid list / Input should be a valid array
    """
    return [(item["loc"], _json_words(item)) for item in error.errors(include_url=False)]


def _json_words(item: ErrorDetails) -> str:
    line: InitErrorDetails = {"type": item["type"], "loc": item["loc"], "input": item["input"]}
    if "ctx" in item:
        line["ctx"] = item["ctx"]
    try:
        worded = ValidationError.from_exception_data("worded", [line], input_type="json")
    except KeyError:
        # A custom error type: pydantic has no wording of it to apply.
        return item["msg"]
    return worded.errors(include_input=False, include_url=False)[0]["msg"]


def _problems(error: ValidationError) -> tuple[str, ...]:
    return tuple(problem_line(loc, message=message, empty="<body>") for loc, message in worded_for_json(error))


def decode_model(model: type[_M], *, response: RawResponse, operation: str) -> _M:
    """Validate a JSON answer into a generated model.

    Args:
        model: The response model class.
        response: The 2xx answer.
        operation: The operation id, for the error message.

    Returns:
        The validated model.

    Raises:
        UnexpectedResponseError: The body does not match the model.
    """
    return _decoded(lambda: model.model_validate_json(response.body), operation=operation)


def decode_adapter(adapter: TypeAdapter[_T], *, response: RawResponse, operation: str) -> _T:
    """Validate a JSON answer whose schema is not a model (a list, a map, a scalar).

    Args:
        adapter: A type adapter for the response type.
        response: The 2xx answer.
        operation: The operation id, for the error message.

    Returns:
        The validated value.

    Raises:
        UnexpectedResponseError: The body does not match the type.
    """
    return _decoded(lambda: adapter.validate_json(response.body), operation=operation)


def decode_exact_model(model: type[_M], *, response: RawResponse, operation: str) -> _M:
    """Validate a JSON answer into a generated model that holds an :data:`AmazonDecimal`, keeping every digit.

    pydantic reads a JSON number through a float, which rounds a decimal past 15 to 17 significant
    digits; this keeps the text of each number with a fraction or an exponent beside that float, and
    an :data:`AmazonDecimal` field takes its decimal from the text. Every other field, and every
    member the model does not declare, gets the float :func:`decode_model` gives it, so a dump writes
    it alike. An answer is refused as :func:`decode_model` refuses it, with the same messages: text
    that is not UTF-8 JSON (a byte order mark, UTF-16, a lone surrogate escape, an integer past
    pydantic's range), and NaN, Infinity or a number past a double's range wherever it stands.

    Args:
        model: The response model class.
        response: The 2xx answer.
        operation: The operation id, for the error message.

    Returns:
        The validated model.

    Raises:
        UnexpectedResponseError: The body is not JSON, or does not match the model.
    """
    return _decoded(lambda: model.model_validate(_exact_json(response.body)), operation=operation)


def decode_exact_adapter(adapter: TypeAdapter[_T], *, response: RawResponse, operation: str) -> _T:
    """As :func:`decode_exact_model`, for an answer whose schema is not a model (a list, a map).

    Args:
        adapter: A type adapter for the response type.
        response: The 2xx answer.
        operation: The operation id, for the error message.

    Returns:
        The validated value.

    Raises:
        UnexpectedResponseError: The body is not JSON, or does not match the type.
    """
    return _decoded(lambda: adapter.validate_python(_exact_json(response.body)), operation=operation)


class _NotJsonError(ValueError):
    """The answer is not JSON; the message says where, as pydantic words it."""


# A \u escape of a UTF-16 surrogate. A rough sieve: a pair, or an escaped backslash before the u,
# matches too and only costs pydantic-core's check of the text.
_SURROGATE_ESCAPE = re.compile(r"\\u[dD][89a-fA-F]")


def _exact_json(body: bytes) -> object:
    """Read ``body`` as JSON with each number that has a fraction or an exponent as a float that keeps its text.

    ``NaN``, ``Infinity`` and a number past a double's range are read as the floats pydantic reads,
    so a field refuses them with the message :func:`decode_model` gives. The text is read as UTF-8
    only, as pydantic-core reads it; where it holds a surrogate escape, pydantic-core judges it first,
    since ``json.loads`` takes a lone one into the text and pydantic-core refuses it.

    Examples:
        >>> parsed = _exact_json(b'{"a": 0.10, "b": 2}')
        >>> parsed, parsed["a"].text
        ({'a': 0.1, 'b': 2}, '0.10')
        >>> _exact_json(b"<html>")
        Traceback (most recent call last):
        ...
        lib_amazon_api.apis._runtime._NotJsonError: expected value at line 1 column 1
    """
    try:
        text = body.decode("utf-8")
        if _SURROGATE_ESCAPE.search(text) is not None:
            pydantic_core.from_json(body)
        parsed: object = json.loads(text, parse_float=_JsonNumber)
    except (ValueError, RecursionError) as exc:
        reason = str(exc)
    else:
        return parsed
    # The refusal names the place as pydantic does, so both decoders word it alike.
    try:
        pydantic_core.from_json(body)
    except ValueError as exc:
        reason = str(exc)
    raise _NotJsonError(reason)


def _decoded(validate: Callable[[], _T], *, operation: str) -> _T:
    """Run ``validate``; a refusal becomes an :class:`UnexpectedResponseError`.

    The error is raised after the ``except`` block, so it carries no ``__context__``: pydantic's
    error, which may hold the answer's values, does not ride along with it.
    """
    try:
        return validate()
    except ValidationError as exc:
        problems = _problems(exc)
    except _NotJsonError as exc:
        problems = (problem_line((), message=f"Invalid JSON: {exc}", empty="<body>"),)
    raise UnexpectedResponseError(operation=operation, problems=problems)
