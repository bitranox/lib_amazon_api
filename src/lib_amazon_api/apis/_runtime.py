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
JSON names reach the Python names through ``validation_alias`` and ``serialization_alias``;
both bases validate by name too and dump by alias, so ``model_dump()`` without arguments gives
the wire form. :data:`OpenEnum` types an enum field of a response: a value Amazon added after
the model was generated stays a plain ``str`` instead of failing the whole response.
:data:`AmazonDatetime` types a date-time field of a response: besides ISO 8601 it reads the
``Mon Oct 28 18:49:32 UTC 2019`` form some of Amazon's answers use.

The generated ``client.py`` files build an :class:`~lib_amazon_api.application.operations.OperationRequest`
with :class:`RequestBuilder` and decode the answer with :func:`decode_model` or
:func:`decode_adapter`.
"""

from __future__ import annotations

import re
import urllib.parse
import warnings
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, ClassVar, TypeVar, cast

import pydantic_core
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, TypeAdapter, ValidationError

from ..application.operations import OperationRequest, OperationSpec, RawResponse
from ..domain.errors import AmazonApiError, ParameterValueError

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Mapping, Sequence

__all__ = [
    "AmazonDatetime",
    "OpenEnum",
    "RequestBuilder",
    "RequestModel",
    "ResponseModel",
    "Scalar",
    "UnexpectedResponseError",
    "check_params",
    "decode_adapter",
    "decode_model",
    "encode_scalar",
    "pager_warned",
    "warn_deprecated",
]

_E = TypeVar("_E", bound=Enum)
_M = TypeVar("_M", bound=BaseModel)
_T = TypeVar("_T")

#: A value a path, query or header parameter accepts.
Scalar = str | int | float | bool | Enum | datetime | date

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


#: How many validation problems an UnexpectedResponseError message names; the rest are counted.
_SHOWN_PROBLEMS = 3


class ResponseModel(BaseModel):
    """Base of every generated model that a response can carry; keeps unknown fields.

    Attributes:
        required_in_requests__: The Python names of the fields the model marks required. An
            answer may leave them out; a request body may not (see :meth:`RequestBuilder.json_body`).
        enums_in_requests__: Each enum-typed field (a value, or a list or map of values) with its
            enum. An answer may hold a value the enum lacks; a request body may not.
        extra_in_requests__: The model allows fields it does not declare. When False, an answer
            may still carry them (kept in ``model_extra``); a request body may not.
    """

    required_in_requests__: ClassVar[frozenset[str]] = frozenset()
    enums_in_requests__: ClassVar[Mapping[str, type[Enum]]] = MappingProxyType({})
    extra_in_requests__: ClassVar[bool] = False

    model_config = ConfigDict(
        extra="allow",
        frozen=True,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        use_attribute_docstrings=True,
    )


class RequestModel(BaseModel):
    """Base of every generated model that only requests carry; refuses unknown fields."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        use_attribute_docstrings=True,
    )


class UnexpectedResponseError(AmazonApiError):
    """A 2xx answer did not match the operation's response model.

    Attributes:
        operation: The operation id.
        problems: One ``<field>: <reason>`` line per validation error (input values left out).
    """

    def __init__(self, *, operation: str, problems: tuple[str, ...]) -> None:
        hidden = len(problems) - _SHOWN_PROBLEMS
        shown = "; ".join(problems[:_SHOWN_PROBLEMS]) + (f" (+{hidden} more)" if hidden > 0 else "")
        super().__init__(f"{operation} answered with a body that does not match its model: {shown}")
        self.operation = operation
        self.problems = problems


def encode_scalar(value: Scalar) -> str:
    """Return the text form of a parameter value.

    Args:
        value: The value; a datetime must carry a timezone.

    Returns:
        ``true``/``false`` for a bool, the value of an enum member, ISO 8601 for dates and times,
        ``str()`` otherwise.

    Raises:
        ParameterValueError: A naive datetime, which would be sent with an unknown offset.

    Examples:
        >>> encode_scalar(True), encode_scalar(5), encode_scalar(date(2026, 1, 2))
        ('true', '5', '2026-01-02')
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ParameterValueError("a datetime parameter needs a timezone (use an aware datetime, for example in UTC)")
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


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


def _check_request_body(value: object) -> None:
    """Refuse a body in which a response model breaks a rule a request model enforces, at any depth."""
    if isinstance(value, ResponseModel):
        refusal = _request_refusal(value)
        if refusal is not None:
            raise TypeError(refusal)
    if isinstance(value, BaseModel):
        for name in type(value).model_fields:
            _check_request_body(getattr(value, name))
    elif isinstance(value, (list, tuple)):
        for item in cast("Sequence[object]", value):
            _check_request_body(item)
    elif isinstance(value, dict):
        for item in cast("Mapping[object, object]", value).values():
            _check_request_body(item)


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
        >>> from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource
        >>> spec = OperationSpec(api="a", operation_id="getItem", method="GET", path="/items/{asin}",
        ...                      rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL))
        >>> builder = RequestBuilder(spec)
        >>> builder.path("asin", "B0 1/2")
        >>> builder.query_csv("marketplaceIds", ["A", "B"])
        >>> builder.query("pageSize", None)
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

    def path(self, name: str, value: Scalar) -> None:
        """Fill the ``{name}`` placeholder, escaping every reserved character (``/`` included).

        Args:
            name: The placeholder name as the model spells it.
            value: The value.

        Raises:
            ParameterValueError: The value is empty, ``.`` or ``..``: those pass the escaping
                unchanged, and the URL would then name another resource (``/orders/v0/orders/..``
                is ``/orders/v0``).
            ValueError: The path has no such placeholder.
        """
        text = encode_scalar(value)
        if text in {"", ".", ".."}:
            raise ParameterValueError(f"{self._spec.operation_id}: {name!r} must not be empty, '.' or '..', which would name another resource")
        self._fill(name, urllib.parse.quote(text, safe=""))

    def greedy_path(self, name: str, value: str) -> None:
        """Fill a placeholder whose value is itself a path (``x-amazon-spds-greedy-path-parameter``).

        The slashes between segments are kept and every other reserved character is escaped. A
        leading slash is dropped: the template already ends in one, and Amazon's own example
        (``/uploads/2020-11-01/uploadDestinations/messaging/v1/...``) has no double slash.

        Args:
            name: The placeholder name as the model spells it.
            value: The path, for example ``aplus/2020-11-01/contentDocuments``.

        Raises:
            ParameterValueError: An empty, ``.`` or ``..`` segment, which would change which
                resource the request names.
            ValueError: The path has no such placeholder.

        Examples:
            >>> from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource
            >>> spec = OperationSpec(api="u", operation_id="createUpload", method="POST", path="/uploads/{resource}",
            ...                      rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL))
            >>> builder = RequestBuilder(spec)
            >>> builder.greedy_path("resource", "/messaging/v1/orders/123-4 5/messages")
            >>> builder.build().path
            '/uploads/messaging/v1/orders/123-4%205/messages'
        """
        segments = value.removeprefix("/").split("/")
        if any(segment in {"", ".", ".."} for segment in segments):
            raise ParameterValueError(f"{self._spec.operation_id}: {name!r} must be a path without empty, '.' or '..' segments")
        self._fill(name, "/".join(urllib.parse.quote(segment, safe="") for segment in segments))

    def _fill(self, name: str, encoded: str) -> None:
        placeholder = "{" + name + "}"
        if placeholder not in self._path:
            raise ValueError(f"{self._spec.operation_id} has no path parameter {name!r}")
        self._path = self._path.replace(placeholder, encoded)

    def query(self, name: str, value: Scalar | None) -> None:
        """Add a query parameter; None leaves it out.

        Args:
            name: The wire name.
            value: The value, or None.
        """
        if value is not None:
            self._query.append((name, encode_scalar(value)))

    def query_csv(self, name: str, values: Sequence[Scalar] | None) -> None:
        """Add an array parameter as one comma-separated value (``collectionFormat: csv``).

        Args:
            name: The wire name.
            values: The values, or None.

        Raises:
            ParameterValueError: A value holds a comma: the joined text would then name other
                values than the ones given (``["1,2"]`` would be read as ``1`` and ``2``).
        """
        if values is None:
            return
        texts = _encode_sequence(name, values)
        # An empty value is sent: it changes no other value, Amazon refuses it, and the sandbox's
        # own error examples rely on it (searchCatalogItems sends marketplaceIds="").
        for text in texts:
            if "," in text:
                raise ParameterValueError(f"{self._spec.operation_id}: {name!r} values must not hold a comma, got {text!r}")
        self._query.append((name, ",".join(texts)))

    def query_multi(self, name: str, values: Sequence[Scalar] | None) -> None:
        """Add an array parameter as one repeated parameter per value (``collectionFormat: multi``).

        Args:
            name: The wire name.
            values: The values, or None.
        """
        if values is not None:
            self._query.extend((name, text) for text in _encode_sequence(name, values))

    def header(self, name: str, value: Scalar | None) -> None:
        """Add a header parameter; None leaves it out.

        Args:
            name: The header name.
            value: The value, or None.
        """
        if value is not None:
            self._headers[name] = encode_scalar(value)

    def json_body(self, value: object) -> None:
        """Set the JSON body: models dump by alias and leave unset (None) fields out.

        Args:
            value: A request model, a list of them, or another JSON-serialisable value.

        Raises:
            TypeError: A response model in the body (one requests and answers share) leaves out
                a field its model requires, carries a field its model does not declare (unless
                the model allows undeclared fields), or holds a value its enum does not have; the
                message names the field as ``<Model>.<field>``.
        """
        _check_request_body(value)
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


def check_params(method: str, params: Mapping[str, object], *, allowed: frozenset[str], required: frozenset[str]) -> None:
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
        >>> check_params("get_item", {"asin": "B0"}, allowed=frozenset({"asin"}), required=frozenset({"asin"}))
        >>> check_params("get_item", {"asn": "B0"}, allowed=frozenset({"asin"}), required=frozenset())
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


def _problems(error: ValidationError) -> tuple[str, ...]:
    lines: list[str] = []
    for item in error.errors(include_input=False, include_url=False):
        location = ".".join(str(part) for part in item["loc"]) or "<body>"
        lines.append(f"{location}: {item['msg']}")
    return tuple(lines)


def decode_model(model: type[_M], response: RawResponse, *, operation: str) -> _M:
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
    try:
        return model.model_validate_json(response.body)
    except ValidationError as exc:
        problems = _problems(exc)
    raise UnexpectedResponseError(operation=operation, problems=problems)


def decode_adapter(adapter: TypeAdapter[_T], response: RawResponse, *, operation: str) -> _T:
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
    try:
        return adapter.validate_json(response.body)
    except ValidationError as exc:
        problems = _problems(exc)
    raise UnexpectedResponseError(operation=operation, problems=problems)
