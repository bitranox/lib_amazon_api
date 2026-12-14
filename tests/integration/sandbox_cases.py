"""The static sandbox entries of Amazon's models, turned into calls of the generated clients.

Every response of a model file may carry ``x-amzn-api-sandbox`` ``static`` entries, each a request
(its parameters by wire name, each as ``{"value": ...}``) and the answer Amazon's static sandbox
gives to a request carrying those values. :func:`static_cases` reads all of them; :func:`call_plan`
turns one entry's parameters into the keyword arguments of the generated method, typed as the
method declares them. The parameter list comes from the generator's own reading of the model, so
the wire names map to the Python names the generated code uses.

An entry the generated client cannot send as written is not called; :func:`call_plan` names why
(a parameter the operation does not have, a value the parameter's type refuses, a required
parameter the entry leaves out that takes no plain text).
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import GenericAlias, MappingProxyType
from typing import TYPE_CHECKING, cast

from generate import GENERATED_FILES
from generate.ir import ListOf, MapOf, Named, OperationDecl, ParamDecl, ParamLocation, Prim, TypeExpr
from generate.naming import package_name
from generate.operations import convert_operations
from generate.schema import SchemaConverter
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from lib_amazon_api.apis._runtime import AmazonDatetime
from lib_amazon_api.domain.marketplaces import MARKETPLACES, Region
from lib_amazon_api.domain.operation_key import OperationKey
from lib_amazon_api.domain.restricted import restricted_operation

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "GRANTLESS_OPERATIONS",
    "MARKETPLACE_FILLER",
    "SANDBOX_HOSTS",
    "CallPlan",
    "StaticCase",
    "call_plan",
    "differences",
    "static_cases",
    "without_nulls",
]

SPEC_MODELS = Path(__file__).resolve().parents[2] / "spec" / "models"
_HTTP_METHODS = ("get", "put", "post", "delete", "patch")

#: Operations Amazon lists as grantless (sp-api-facts.md, section 1), by package and operation id,
#: with the member name of the scope their token is requested for.
GRANTLESS_OPERATIONS: Mapping[tuple[str, str], str] = {
    ("notifications_v1", "createDestination"): "NOTIFICATIONS",
    ("notifications_v1", "deleteDestination"): "NOTIFICATIONS",
    ("notifications_v1", "getDestination"): "NOTIFICATIONS",
    ("notifications_v1", "getDestinations"): "NOTIFICATIONS",
    ("notifications_v1", "getSubscriptionById"): "NOTIFICATIONS",
    ("notifications_v1", "deleteSubscriptionById"): "NOTIFICATIONS",
    ("application_2023_11_30", "rotateApplicationClientSecret"): "CLIENT_CREDENTIAL_ROTATION",
    ("tracking_2026_01_30", "getShipmentTracking"): "SHIPMENTS_TRACK",
}

#: Operations the hosted sandbox serves on one host only, by package and operation id, with that
#: host's region. MEASURED 2026-12-12: each entry of these operations was sent to all three sandbox
#: hosts; the other two answered 403 "Access to requested resource is denied." to every entry, the
#: listed one answered as the entry says (or, for some error entries, with another error). An
#: entry of such an operation goes to the listed host whatever marketplace it names: the EU host
#: answers getPaymentMethods for the US store its entry names.
SANDBOX_HOSTS: Mapping[tuple[str, str], Region] = MappingProxyType(
    {
        ("product_pricing_2022_05_01", "getFeaturedOfferExpectedPriceBatch"): Region.EU,
        ("seller_wallet_2024_03_01", "getAccount"): Region.EU,
        ("seller_wallet_2024_03_01", "getTransaction"): Region.EU,
        ("seller_wallet_2024_03_01", "getTransferSchedule"): Region.EU,
        ("seller_wallet_2024_03_01", "listAccountBalances"): Region.EU,
        ("seller_wallet_2024_03_01", "listAccountTransactions"): Region.EU,
        ("seller_wallet_2024_03_01", "listAccounts"): Region.EU,
        ("seller_wallet_2024_03_01", "listTransferSchedules"): Region.EU,
        ("seller_wallet_2024_03_01", "updateTransferSchedule"): Region.EU,
        ("transfers_2024_06_01", "getPaymentMethods"): Region.EU,
    }
)

#: The marketplace a left-out required marketplace parameter is sent with: the US store, which the
#: static entries name almost everywhere they name one.
MARKETPLACE_FILLER = "ATVPDKIKX0DER"

_PRIMS: dict[str, object] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "_dt.datetime": dt.datetime,
    "_dt.date": dt.date,
    "_JsonValue": JsonValue,
}
_DATETIME: TypeAdapter[dt.datetime] = TypeAdapter(AmazonDatetime)
_REGIONS: dict[str, Region] = {marketplace.marketplace_id: marketplace.region for marketplace in MARKETPLACES}


def _strings(value: JsonValue) -> list[str]:
    """Every string inside ``value``, depth first."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


@dataclass(frozen=True, slots=True)
class StaticCase:
    """One static sandbox entry of one operation.

    Attributes:
        stem: The model file's stem (``ordersV0``).
        package: The generated package (``orders_v0``).
        operation: The generated operation (method name, parameters, HTTP method).
        status: The HTTP status the entry answers with.
        index: The entry's position among that status's entries.
        parameters: The entry's request parameters as the model writes them.
        response: The canned answer.
    """

    stem: str
    package: str
    operation: OperationDecl
    status: int
    index: int
    parameters: dict[str, JsonValue]
    response: JsonValue

    @property
    def case_id(self) -> str:
        """``package:operationId:status:index``, the test id."""
        return f"{self.package}:{self.operation.operation_id}:{self.status}:{self.index}"

    @property
    def region(self) -> Region:
        """The region whose sandbox host the entry goes to.

        An operation the sandbox serves on one host only goes to that host (:data:`SANDBOX_HOSTS`).
        Any other entry goes to the region of the first marketplace id it names, else NA: the
        sandbox host of another region refuses an entry's store ("The marketplaces you provided
        are not valid for region"), and an entry that names none matches on the NA host.
        """
        host = SANDBOX_HOSTS.get((self.package, self.operation.operation_id))
        if host is not None:
            return host
        return next((_REGIONS[value] for value in _strings(self.parameters) if value in _REGIONS), Region.NA)

    @property
    def restricted(self) -> bool:
        """Amazon lists the operation as restricted (it takes a Restricted Data Token)."""
        return restricted_operation(OperationKey(api=self.package, operation_id=self.operation.operation_id)) is not None

    @property
    def grantless_scope(self) -> str | None:
        """The grantless scope's member name, or None for an operation that needs authorization."""
        return GRANTLESS_OPERATIONS.get((self.package, self.operation.operation_id))


@cache
def _document(relative: str) -> dict[str, object]:
    document: dict[str, object] = json.loads((SPEC_MODELS / relative).read_text(encoding="utf-8"))
    return document


@cache
def _operations(relative: str) -> dict[tuple[str, str], OperationDecl]:
    """Every operation of a model file, keyed (HTTP method in upper case, path)."""
    document = _document(relative)
    converter = SchemaConverter(document, where=Path(relative).name)
    converter.convert_definitions()
    result = convert_operations(document, converter, file_name=Path(relative).name)
    return {(operation.http_method, operation.path): operation for operation in result.operations}


def _package(relative: str) -> str:
    info = cast("dict[str, object]", _document(relative)["info"])
    return package_name(Path(relative).stem, str(info["version"]))


def _entries(raw: object) -> list[dict[str, JsonValue]]:
    """The static entries of one response object (none when it carries no sandbox block)."""
    response = cast("dict[str, object]", raw)
    sandbox = cast("dict[str, object]", response.get("x-amzn-api-sandbox") or {})
    return cast("list[dict[str, JsonValue]]", sandbox.get("static") or [])


def _file_cases(relative: str) -> list[StaticCase]:
    found: list[StaticCase] = []
    operations = _operations(relative)
    paths = cast("dict[str, dict[str, object]]", _document(relative)["paths"])
    for path, item in paths.items():
        for method in (method for method in _HTTP_METHODS if method in item):
            raw_operation = cast("dict[str, object]", item[method])
            operation = operations[(method.upper(), path)]
            for status, response in cast("dict[str, object]", raw_operation["responses"]).items():
                for index, entry in enumerate(_entries(response)):
                    request = cast("dict[str, JsonValue]", entry.get("request") or {})
                    parameters = cast("dict[str, JsonValue]", request.get("parameters") or {})
                    found.append(StaticCase(Path(relative).stem, _package(relative), operation, int(status), index, parameters, entry.get("response")))
    return found


@cache
def static_cases() -> tuple[StaticCase, ...]:
    """Return every static sandbox entry of every generated model file, in file and model order."""
    return tuple(case for relative in GENERATED_FILES for case in _file_cases(relative))


def _runtime_type(expr: TypeExpr, models: object) -> object:
    """The Python type a generated method declares for a parameter of type ``expr``."""
    if isinstance(expr, Prim):
        return _PRIMS[expr.text]
    if isinstance(expr, Named):
        named: object = getattr(models, expr.name)
        return named
    if isinstance(expr, ListOf):
        return GenericAlias(list, (_runtime_type(expr.item, models),))
    assert isinstance(expr, MapOf)
    return GenericAlias(dict, (str, _runtime_type(expr.value, models)))


@cache
def _adapter(package: str, expr: TypeExpr) -> TypeAdapter[object]:
    """The adapter of a parameter type (built once: a large request model takes long to build)."""
    models = importlib.import_module(f"lib_amazon_api.apis.{package}.models")
    return TypeAdapter(cast("type[object]", _runtime_type(expr, models)))


def _in_utc(value: object) -> object:
    """Return ``value`` with every date-time without a zone, at any depth of a body, read as UTC."""
    if isinstance(value, dt.datetime) and value.tzinfo is None:
        return value.replace(tzinfo=dt.UTC)
    if isinstance(value, BaseModel):
        return value.model_copy(update={name: _in_utc(getattr(value, name)) for name in type(value).model_fields})
    if isinstance(value, list):
        return [_in_utc(item) for item in cast("list[object]", value)]
    if isinstance(value, dict):
        return {key: _in_utc(item) for key, item in cast("dict[object, object]", value).items()}
    return value


def _typed(param: ParamDecl, value: JsonValue, package: str) -> object:
    # A date-time the entry writes without a zone names no instant, and the client refuses it, in
    # a parameter and in a body alike; sent as UTC it still matches the entry.
    return _in_utc(_adapter(package, param.type).validate_python(value))


def _filler(param: ParamDecl) -> JsonValue | None:
    """A value for a required text parameter the entry leaves out, or None when it takes no plain text."""
    item = param.type.item if isinstance(param.type, ListOf) else param.type
    if not isinstance(item, Prim) or item.text != "str":
        return None
    text = MARKETPLACE_FILLER if "marketplaceid" in param.wire_name.lower() else "TEST"
    return [text] if isinstance(param.type, ListOf) else text


def _parameter_for(name: str, case: StaticCase) -> ParamDecl | None:
    """The parameter an entry's name stands for: its wire name, or ``body`` for the one body parameter."""
    found = next((param for param in case.operation.params if param.wire_name == name), None)
    if found is None and name == "body":
        bodies = [param for param in case.operation.params if param.location is ParamLocation.BODY]
        found = bodies[0] if len(bodies) == 1 else None
    return found


@dataclass(frozen=True, slots=True)
class CallPlan:
    """How one static entry is sent.

    Attributes:
        arguments: The keyword arguments by Python name, typed as the generated method declares them.
        filled: Wire names of required parameters the entry leaves out, sent with a filler value
            (the static sandbox matches the parameters an entry names; the request must still
            carry every required one).
    """

    arguments: dict[str, object]
    filled: tuple[str, ...]


def call_plan(case: StaticCase) -> CallPlan | str:
    """Return how ``case``'s request is sent through the generated client, or why it cannot be.

    Args:
        case: The static entry.

    Returns:
        The plan; or a sentence naming why the entry cannot be sent through the generated client as
        written.
    """
    arguments: dict[str, object] = {}
    for name, entry in case.parameters.items():
        param = _parameter_for(name, case)
        if param is None:
            return f"the entry names {name!r}, which is no parameter of the operation"
        if not isinstance(entry, dict) or "value" not in entry:
            return f"the entry's {name!r} has no 'value' key"
        try:
            arguments[param.py_name] = _typed(param, entry["value"], case.package)
        except ValidationError as exc:
            return f"the entry's {name!r} does not fit the parameter's type: {exc.errors()[0]['msg']}"
    filled: list[str] = []
    for param in (param for param in case.operation.params if param.required and param.py_name not in arguments):
        filler = _filler(param)
        if filler is None:
            return f"the entry leaves out the required parameter {param.wire_name!r}, which takes no plain text"
        arguments[param.py_name] = filler
        filled.append(param.wire_name)
    return CallPlan(arguments, tuple(filled))


def without_nulls(value: JsonValue) -> JsonValue:
    """Drop every JSON null (a decoded model leaves absent and null alike out of its dump)."""
    if isinstance(value, dict):
        return {key: without_nulls(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [without_nulls(item) for item in value]
    return value


def _same_instant(left: str, right: str) -> bool:
    try:
        return _DATETIME.validate_python(left) == _DATETIME.validate_python(right)
    except ValidationError:
        return False


def differences(expected: JsonValue, actual: JsonValue, where: str = "$") -> list[str]:
    """Return each place where ``actual`` differs from ``expected`` (a date-time in another form for the same instant is no difference).

    Examples:
        >>> differences({"a": 1, "b": [1, 2]}, {"a": 1, "b": [1, 3]})
        ['$.b[1]: 2 -> 3']
        >>> differences({"at": "2024-01-01T00:00:00.000Z"}, {"at": "2024-01-01T00:00:00Z"})
        []
    """
    if isinstance(expected, dict) and isinstance(actual, dict):
        keys = sorted(set(expected) | set(actual))
        return [diff for key in keys for diff in differences(expected.get(key), actual.get(key), f"{where}.{key}")]
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        pairs = enumerate(zip(expected, actual, strict=True))
        return [diff for index, (left, right) in pairs for diff in differences(left, right, f"{where}[{index}]")]
    if expected == actual or (isinstance(expected, str) and isinstance(actual, str) and _same_instant(expected, actual)):
        return []
    return [f"{where}: {expected!r} -> {actual!r}"]
