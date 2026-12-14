"""Amazon's own sandbox request examples pass the limit checks, except three examples of a refusal.

Every static ``x-amzn-api-sandbox`` entry names the request it answers (``request.parameters``,
wire names with their values). Each one the generated client can build is sent through the
generated method, request builder and all, to a transport that stops before decoding; none may be
refused for a limit but those in :data:`BREAKS_A_LIMIT`, examples of a 400 answer whose values
Amazon refuses too. An example the client refuses before any limit is checked (a required parameter
the example leaves out, a value its own model refuses) has its raw values checked against the same
limits, so every one of the 952 examples is held to them.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import warnings
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import GenericAlias, ModuleType
from typing import TYPE_CHECKING, Any, cast

import pytest
from generate import GENERATED_FILES
from generate.ir import Limits as IrLimits
from generate.ir import ListOf, MapOf, ModelDecl, Named, NamedKind, OperationDecl, ParamDecl, ParamLocation, Prim, TypeExpr
from generate.naming import package_name
from generate.operations import convert_operations
from generate.schema import SchemaConverter
from pydantic import JsonValue, TypeAdapter, ValidationError

from lib_amazon_api.apis._runtime import Limits, check_limits
from lib_amazon_api.domain.errors import ParameterValueError, RequestLimitError

if TYPE_CHECKING:
    from lib_amazon_api.application.operations import OperationRequest, RawResponse

SPEC_MODELS = Path(__file__).resolve().parents[1] / "spec" / "models"
_PRIMS: dict[str, object] = {"str": str, "int": int, "float": float, "bool": bool, "_dt.datetime": dt.datetime, "_dt.date": dt.date, "_JsonValue": JsonValue}
_EMPTY_VALUE = "an example of a 400 answer: the empty value is what Amazon refuses"

#: Examples whose values break limits their model declares, keyed (model file stem, operationId,
#: status, index of the example), with each breach ("<field> <limit>", in walk order) and why the
#: example carries such a value.
BREAKS_A_LIMIT: dict[tuple[str, str, str, int], tuple[tuple[str, ...], str]] = {
    ("easyShip_2022-03-23", "listHandoverSlots", "400", 1): (("ListHandoverSlotsRequest.marketplace_id minLength 1",), _EMPTY_VALUE),
    ("easyShip_2022-03-23", "createScheduledPackage", "400", 0): (("TimeSlot.slot_id minLength 1",), _EMPTY_VALUE),
    ("easyShip_2022-03-23", "updateScheduledPackages", "400", 0): (
        ("UpdateScheduledPackagesRequest.marketplace_id minLength 1", "TimeSlot.slot_id minLength 1"),
        _EMPTY_VALUE,
    ),
}


@dataclass(frozen=True, slots=True)
class _Case:
    stem: str
    operation: OperationDecl
    status: str
    index: int
    parameters: dict[str, Any]

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.stem, self.operation.operation_id, self.status, self.index)


@dataclass(frozen=True, slots=True)
class _File:
    package: str
    models: dict[str, ModelDecl]
    operations: dict[tuple[str, str], OperationDecl]


class _RequestSentError(Exception):
    """Raised by the transport once a request is built: the answer is not under test."""


class _StopTransport:
    def call(self, request: OperationRequest) -> RawResponse:
        raise _RequestSentError(request)


@cache
def _file(stem: str) -> _File:
    relative = next(relative for relative in GENERATED_FILES if Path(relative).stem == stem)
    document: dict[str, Any] = json.loads((SPEC_MODELS / relative).read_text(encoding="utf-8"))
    converter = SchemaConverter(document, where=Path(relative).name)
    converter.convert_definitions()
    operations = convert_operations(document, converter, file_name=Path(relative).name).operations
    return _File(package_name(stem, str(document["info"]["version"])), converter.models, {(op.path, op.http_method): op for op in operations})


def _cases() -> list[_Case]:
    found: list[_Case] = []
    for relative in GENERATED_FILES:
        stem = Path(relative).stem
        document: dict[str, Any] = json.loads((SPEC_MODELS / relative).read_text(encoding="utf-8"))
        for path, item in document["paths"].items():
            for method, operation in item.items():
                if not isinstance(operation, dict) or "responses" not in operation:
                    continue
                decl = _file(stem).operations[(path, method.upper())]
                for status, response in cast("dict[str, dict[str, Any]]", operation["responses"]).items():
                    sandbox: dict[str, Any] = response.get("x-amzn-api-sandbox") or {}
                    static: list[dict[str, Any]] = sandbox.get("static", [])
                    found.extend(
                        _Case(stem, decl, status, index, entry["request"].get("parameters", {})) for index, entry in enumerate(static) if "request" in entry
                    )
    return found


_CASES = _cases()


def _param(case: _Case, wire: str) -> ParamDecl:
    """The parameter an example names; an example names the body ``body`` whatever the model calls it."""
    by_wire = {param.wire_name: param for param in case.operation.params}
    if wire in by_wire:
        return by_wire[wire]
    return next(param for param in case.operation.params if param.location is ParamLocation.BODY and wire == "body")


def _given(case: _Case) -> dict[str, tuple[ParamDecl, Any]]:
    """The parameters the example gives a value (an entry without one matches any value), by wire name."""
    return {wire: (_param(case, wire), holder["value"]) for wire, holder in case.parameters.items() if "value" in holder}


def _runtime_limits(limits: IrLimits | None) -> Limits | None:
    if limits is None or not limits.checked:
        return None
    return Limits(
        min_items=limits.min_items,
        max_items=limits.max_items,
        min_length=limits.min_length,
        max_length=limits.max_length,
        minimum=limits.minimum,
        maximum=limits.maximum,
        exclusive_minimum=limits.exclusive_minimum,
        exclusive_maximum=limits.exclusive_maximum,
        pattern=limits.pattern,
        items=_runtime_limits(limits.items),
    )


def _runtime_type(expr: TypeExpr, models: ModuleType) -> Any:
    """The Python type a parameter's IR type names in the imported generated package."""
    if isinstance(expr, Prim):
        return _PRIMS[expr.text]
    if isinstance(expr, Named):
        return getattr(models, expr.name)
    if isinstance(expr, ListOf):
        return GenericAlias(list, (_runtime_type(expr.item, models),))
    assert isinstance(expr, MapOf)
    return GenericAlias(dict, (str, _runtime_type(expr.value, models)))


def _send(case: _Case) -> str:
    """Send the example through the generated method; return ``sent``, the limit refusal, or why it was refused before limits."""
    package = _file(case.stem).package
    models = importlib.import_module(f"lib_amazon_api.apis.{package}.models")
    client_module = importlib.import_module(f"lib_amazon_api.apis.{package}.client")
    client: Any = next(getattr(client_module, name) for name in client_module.__all__ if name.endswith("Client"))(_StopTransport())
    try:
        params: dict[str, object] = {}
        for param, value in _given(case).values():
            body_type = _runtime_type(param.type, models)
            params[param.py_name] = TypeAdapter(body_type).validate_python(value) if param.location is ParamLocation.BODY else value
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            getattr(client, case.operation.method_name)(**params)
    except _RequestSentError:
        return "sent"
    except RequestLimitError as exc:
        return f"limit: {exc}"
    except (TypeError, ValidationError, ParameterValueError) as exc:
        return f"refused before limits: {type(exc).__name__}"
    return "returned without sending"


def _raw_breaches(value: object, expr: TypeExpr, models: dict[str, ModelDecl], limits: IrLimits | None, field: str) -> list[str]:
    """Every limit a raw JSON value breaks, at any depth of the type it is sent as."""
    found: list[str] = []
    try:
        check_limits(value, limits=_runtime_limits(limits), operation="example", field=field)
    except RequestLimitError as exc:
        found.append(f"{exc.field} {exc.keyword.value} {exc.bound}")
    if isinstance(expr, Named) and expr.kind is NamedKind.MODEL and isinstance(value, dict):
        raw = cast("dict[str, object]", value)
        for item in models[expr.name].fields:
            if item.json_name in raw:
                found += _raw_breaches(raw[item.json_name], item.type, models, item.limits, f"{expr.name}.{item.py_name}")
    elif isinstance(expr, ListOf) and isinstance(value, list):
        for entry in cast("list[object]", value):
            found += _raw_breaches(entry, expr.item, models, None, field)
    elif isinstance(expr, MapOf) and isinstance(value, dict):
        for entry in cast("dict[str, object]", value).values():
            found += _raw_breaches(entry, expr.value, models, None, field)
    return found


def _case_breaches(case: _Case) -> list[str]:
    models = _file(case.stem).models
    return [found for wire, (param, value) in _given(case).items() for found in _raw_breaches(value, param.type, models, param.limits, repr(wire))]


@pytest.mark.os_agnostic
def test_the_model_set_carries_the_expected_number_of_request_examples() -> None:
    assert len(_CASES) == 952
    assert set(BREAKS_A_LIMIT) <= {case.key for case in _CASES}


@pytest.mark.os_agnostic
def test_every_request_example_the_client_can_build_passes_the_limit_checks_but_the_known_refusals() -> None:
    outcomes = {case.key: _send(case) for case in _CASES}

    refused = {key: outcome for key, outcome in outcomes.items() if outcome.startswith("limit: ")}
    first_breach = {key: BREAKS_A_LIMIT[key][0][0].split(" ", 1) for key in refused if key in BREAKS_A_LIMIT}

    # createScheduledPackage's example also lacks marketplaceId, so its model refuses it first.
    assert set(refused) == set(BREAKS_A_LIMIT) - {("easyShip_2022-03-23", "createScheduledPackage", "400", 0)}
    assert all(f"{field} must " in refused[key] and f"({limit} in the model)" in refused[key] for key, (field, limit) in first_breach.items())
    assert sum(outcome == "sent" for outcome in outcomes.values()) == 615
    assert "returned without sending" not in outcomes.values()


@pytest.mark.os_agnostic
def test_no_request_example_carries_a_value_outside_its_limits_but_the_known_refusals() -> None:
    breaches = {case.key: found for case in _CASES if (found := _case_breaches(case))}

    assert breaches == {key: list(found) for key, (found, _) in BREAKS_A_LIMIT.items()}
