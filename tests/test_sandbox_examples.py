"""Every static sandbox answer of every model file decodes into its generated type and dumps back.

Amazon's models carry ``x-amzn-api-sandbox`` examples on their responses. Each example's body is
decoded with the type the generator derives for that response (through the same schema converter,
looked up by name in the generated ``models`` module) and dumped again (JSON mode,
wire names, no ``None``); the dump must equal the example. Two differences are not counted: a
JSON ``null`` the example spells out (the model drops it, like an absent key), and a date-time
written in another form for the same instant (``.000Z`` against ``Z``, or Amazon's
``Mon Oct 28 18:49:32 UTC 2019`` against the ISO 8601 the dump writes). An answer the client
returns None for (no schema, or a 204) must carry an empty example. Which type the generated
client picks for which 2xx status is pinned by the generator's own tests (test_generator_constructs
and test_generator_amazon_constructs), which drive generated clients through a recording transport.

Response models are lenient: an example that leaves out a field its schema marks required
decodes, and the field reads None. Only an example whose value cannot be read at all is refused.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from types import GenericAlias
from typing import Any, cast

import pytest
from generate import GENERATED_FILES
from generate.ir import ListOf, MapOf, Named, NamedKind, Prim, TypeExpr
from generate.naming import package_name, pascal_case
from generate.schema import SchemaConverter
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from lib_amazon_api.apis._runtime import AmazonDatetime, OpenEnum

SPEC_MODELS = Path(__file__).resolve().parents[1] / "spec" / "models"
_HTTP_METHODS = frozenset({"get", "put", "post", "delete", "patch"})
_PRIMS: dict[str, object] = {
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "_dt.datetime": dt.datetime,
    "_AmazonDatetime": AmazonDatetime,
    "_dt.date": dt.date,
    "_JsonValue": JsonValue,
}
# Reads both forms a response date-time may take, so an example in Amazon's form and the ISO 8601
# its dump writes compare as the same instant.
_DATETIME: TypeAdapter[dt.datetime] = TypeAdapter(AmazonDatetime)

#: Examples whose values contradict their own schema, keyed (model file stem, operationId, status,
#: index of the example) with Amazon's contradiction as the reason. A date or date-time that is no
#: date cannot be decoded into one, so the generated type refuses these examples.
CONTRADICTING: dict[tuple[str, str, str, int], str] = {
    ("customerFeedback_2024-06-01", "getItemReviewTrends", "200", 0): "dateRange.endDate 2024-02-30 is not a date",
}

#: Examples whose date-times use Amazon's ``Mon Oct 28 18:49:32 UTC 2019`` form instead of ISO 8601.
#: Response date-times read that form, so they take the ordinary round-trip test.
AMAZON_DATE_FORM: dict[tuple[str, str, str, int], str] = {
    ("productFeesV0", "getMyFeesEstimateForSKU", "200", 0): "TimeOfFeesEstimation says Mon Oct 28 18:49:32 UTC 2019",
    ("productFeesV0", "getMyFeesEstimateForASIN", "200", 0): "TimeOfFeesEstimation says Mon Oct 28 18:49:32 UTC 2019",
    ("productFeesV0", "getMyFeesEstimates", "200", 0): "TimeOfFeesEstimation says Mon Oct 28 18:49:32 UTC 2019",
}

#: Examples that leave out fields their schema marks required. The lenient response models decode
#: them (the missing fields read None), so they take the ordinary round-trip test.
OMITS_REQUIRED: dict[tuple[str, str, str, int], str] = {
    ("fulfillmentInboundV0", "getShipments", "200", 0): "InboundShipmentInfo requires AreCasesRequired; the example omits it",
    ("sellers", "getAccount", "200", 0): "Marketplace requires defaultCurrencyCode and defaultLanguageCode; the example omits both",
    ("shipping", "getShipment", "200", 0): "Address requires name, addressLine1, stateOrRegion, city, countryCode, postalCode; shipFrom and shipTo are {}",
    ("supplySources_2020-07-01", "getSupplySources", "200", 0): "Address requires name; the example's address has none",
    ("supplySources_2020-07-01", "getSupplySource", "200", 0): "Address requires name; the example's address has none",
    ("vendorOrders", "getPurchaseOrders", "200", 6): "Order requires purchaseOrderState and OrderDetails purchaseOrderStateChangedDate; the example omits both",
    ("vendorOrders", "getPurchaseOrder", "200", 1): "Order requires purchaseOrderState and OrderDetails purchaseOrderStateChangedDate; the example omits both",
}


class _Static(BaseModel):
    model_config = ConfigDict(extra="ignore")
    response: JsonValue = None


class _Sandbox(BaseModel):
    model_config = ConfigDict(extra="ignore")
    static: list[_Static] = Field(default_factory=list[_Static])


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    body_schema: dict[str, JsonValue] | None = Field(default=None, alias="schema")
    sandbox: _Sandbox | None = Field(default=None, alias="x-amzn-api-sandbox")


class _Operation(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    operation_id: str = Field(alias="operationId")
    responses: dict[str, _Response]


@dataclass(frozen=True, slots=True)
class _Case:
    stem: str
    operation: str
    status: str
    index: int
    body: JsonValue

    @property
    def key(self) -> tuple[str, str, str, int]:
        return (self.stem, self.operation, self.status, self.index)


@cache
def _raw(stem: str) -> dict[str, object]:
    relative = next(relative for relative in GENERATED_FILES if Path(relative).stem == stem)
    document: dict[str, object] = json.loads((SPEC_MODELS / relative).read_text(encoding="utf-8"))
    return document


def _operations(stem: str) -> list[tuple[str, str, _Operation]]:
    """Return (path, method, operation) of every operation of one model file."""
    paths = cast("dict[str, dict[str, object]]", _raw(stem)["paths"])
    found: list[tuple[str, str, _Operation]] = []
    for path, item in paths.items():
        found.extend((path, method, _Operation.model_validate(raw)) for method, raw in item.items() if method in _HTTP_METHODS)
    return found


def _cases() -> list[_Case]:
    found: list[_Case] = []
    for stem in (Path(relative).stem for relative in GENERATED_FILES):
        for _, _, operation in _operations(stem):
            for status, response in operation.responses.items():
                static = response.sandbox.static if response.sandbox else []
                found.extend(
                    _Case(stem, operation.operation_id, status, index, entry.response)
                    for index, entry in enumerate(static)
                    if "response" in entry.model_fields_set
                )
    return found


_CASES = _cases()


@cache
def _converter(stem: str) -> tuple[SchemaConverter, str]:
    document = _raw(stem)
    converter = SchemaConverter(document, where=f"{stem}.json")
    converter.convert_definitions()
    info = cast("dict[str, object]", document["info"])
    return converter, package_name(stem, str(info["version"]))


def _open_enum(enum: object) -> object:
    """``OpenEnum[enum]`` for an enum class known only at run time."""
    alias = cast("GenericAlias", OpenEnum)
    return alias[enum]


def _runtime_type(expr: TypeExpr, models: object) -> object:
    if isinstance(expr, Prim):
        return _PRIMS[expr.response_text or expr.text]
    if isinstance(expr, Named):
        named: object = getattr(models, expr.name)
        return _open_enum(named) if expr.kind is NamedKind.ENUM else named
    if isinstance(expr, ListOf):
        return GenericAlias(list, (_runtime_type(expr.item, models),))
    assert isinstance(expr, MapOf)
    return GenericAlias(dict, (str, _runtime_type(expr.value, models)))


@cache
def _adapter(stem: str, operation_id: str, status: str) -> TypeAdapter[object] | None:
    """Return the adapter of the type the client decodes this answer with, or None for no body."""
    converter, package = _converter(stem)
    path, method, operation = next(entry for entry in _operations(stem) if entry[2].operation_id == operation_id and status in entry[2].responses)
    schema = operation.responses[status].body_schema
    if schema is None or status == "204":
        return None
    where = f"{stem}.json#/paths/{path}/{method}/responses/{status}/schema"
    expr = converter.type_of(schema, owner=pascal_case(operation_id), prop=f"Response{status}", where=where)
    models = importlib.import_module(f"lib_amazon_api.apis.{package}.models")
    return TypeAdapter(cast("type[object]", _runtime_type(expr, models)))


def _without_nulls(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {key: _without_nulls(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_without_nulls(item) for item in value]
    return value


def _same_instant(left: str, right: str) -> bool:
    try:
        return _DATETIME.validate_python(left) == _DATETIME.validate_python(right)
    except ValidationError:
        return False


def _differences(expected: JsonValue, actual: JsonValue, where: str = "$") -> list[str]:
    if isinstance(expected, dict) and isinstance(actual, dict):
        keys = sorted(set(expected) | set(actual))
        return [diff for key in keys for diff in _differences(expected.get(key), actual.get(key), f"{where}.{key}")]
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        pairs = enumerate(zip(expected, actual, strict=True))
        return [diff for index, (left, right) in pairs for diff in _differences(left, right, f"{where}[{index}]")]
    if expected == actual or (isinstance(expected, str) and isinstance(actual, str) and _same_instant(expected, actual)):
        return []
    return [f"{where}: {expected!r} -> {actual!r}"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("case", _CASES, ids=lambda case: f"{case.stem}:{case.operation}:{case.status}:{case.index}")
def test_every_sandbox_answer_decodes_and_dumps_back_unchanged(case: _Case) -> None:
    adapter = _adapter(case.stem, case.operation, case.status)
    if adapter is None:
        assert case.body in ({}, ""), f"{case.key}: a body for an answer the client returns None for"
        return
    if case.key in CONTRADICTING:
        with pytest.raises(ValidationError):
            adapter.validate_python(case.body)
        return

    decoded = adapter.validate_python(case.body)
    dumped: JsonValue = adapter.dump_python(decoded, mode="json", exclude_none=True)

    assert _differences(_without_nulls(case.body), dumped) == []


@pytest.mark.os_agnostic
def test_the_model_set_carries_the_expected_number_of_examples() -> None:
    keys = {case.key for case in _CASES}

    assert len(_CASES) == 942
    assert set(CONTRADICTING) <= keys
    assert set(OMITS_REQUIRED) <= keys
    assert set(AMAZON_DATE_FORM) <= keys
    assert not set(CONTRADICTING) & set(OMITS_REQUIRED)
    assert not set(CONTRADICTING) & set(AMAZON_DATE_FORM)


@pytest.mark.os_agnostic
def test_a_required_field_the_example_leaves_out_reads_none() -> None:
    case = next(case for case in _CASES if case.key == ("sellers", "getAccount", "200", 0))
    adapter = _adapter(case.stem, case.operation, case.status)
    assert adapter is not None

    account = cast("Any", adapter.validate_python(case.body))
    marketplace = account.payload.marketplace_participation_list[0].marketplace

    assert (marketplace.default_currency_code, marketplace.default_language_code) == (None, None)
    assert marketplace.id_


@pytest.mark.os_agnostic
@pytest.mark.parametrize("key", sorted(AMAZON_DATE_FORM), ids=lambda key: f"{key[0]}:{key[1]}")
def test_a_fee_estimate_in_amazons_date_form_reads_as_that_utc_instant(key: tuple[str, str, str, int]) -> None:
    case = next(case for case in _CASES if case.key == key)
    adapter = _adapter(case.stem, case.operation, case.status)
    assert adapter is not None

    decoded: object = adapter.dump_python(adapter.validate_python(case.body), exclude_none=True)

    written = json.dumps(case.body).count('"Mon Oct 28 18:49:32 UTC 2019"')

    assert written > 0
    assert _datetimes(decoded) == [dt.datetime(2019, 10, 28, 18, 49, 32, tzinfo=dt.UTC)] * written


def _datetimes(value: object) -> list[dt.datetime]:
    """Every datetime in a Python-mode dump, depth first."""
    if isinstance(value, dt.datetime):
        return [value]
    if isinstance(value, dict):
        return [found for item in cast("dict[str, object]", value).values() for found in _datetimes(item)]
    if isinstance(value, list):
        return [found for item in cast("list[object]", value) for found in _datetimes(item)]
    return []
