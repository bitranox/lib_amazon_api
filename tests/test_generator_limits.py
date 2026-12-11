"""The generator turns the limits a model declares into request checks, on a small Swagger file.

Limits reach the request side only: a model a request can carry (request-only or shared) gets a
``limits_in_requests__`` table, each limited path, query, header or body parameter an entry in its
operation's ``_<METHOD>_LIMITS`` table, and a model only answers carry gets nothing. An alias
brings its limits to every place that refers to it, an array its items'. A keyword written on a
kind of value it does not apply to is left out and reported; limits on a map's values, a
malformed limit and a request pattern the client's regex engine cannot compile are refused.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

import pytest
from generate import UnhandledConstructError, build_file
from generator_harness import RecordingTransport, answer, imported_package, models_of, variant, write_fixture

from lib_amazon_api.apis._runtime import Limits
from lib_amazon_api.domain.errors import RequestLimitError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from types import ModuleType

RATE = "Do it.\n\n**Usage Plan:**\n\n| Rate (requests per second) | Burst |\n| ---- | ---- |\n| 1 | 5 |\n"
FIXTURE: dict[str, Any] = {
    "swagger": "2.0",
    "info": {"title": "Limited API", "version": "2024-01-01"},
    "paths": {
        "/limited/2024-01-01/boxes/{boxId}": {
            "put": {
                "operationId": "putBox",
                "description": RATE,
                "parameters": [
                    {"name": "boxId", "in": "path", "required": True, "type": "string", "pattern": "^B-[0-9]+$"},
                    {
                        "name": "marketplaceIds",
                        "in": "query",
                        "required": True,
                        "type": "array",
                        "maxItems": 2,
                        "items": {"type": "string", "maxLength": 4},
                    },
                    {"name": "pageSize", "in": "query", "type": "integer", "minimum": 1, "maximum": 20},
                    {"name": "x-amzn-Trace", "in": "header", "type": "string", "maxLength": 8},
                    {"name": "body", "in": "body", "required": True, "schema": {"$ref": "#/definitions/BoxRequest"}},
                ],
                "responses": {"200": {"description": "ok", "schema": {"$ref": "#/definitions/BoxResponse"}}},
            },
        },
        "/limited/2024-01-01/labels": {
            "post": {
                "operationId": "postLabels",
                "description": RATE,
                "parameters": [{"name": "body", "in": "body", "required": True, "schema": {"$ref": "#/definitions/LabelList"}}],
                "responses": {"204": {"description": "done"}},
            },
            "get": {
                "operationId": "getLabels",
                "description": RATE,
                "parameters": [{"name": "kind", "in": "query", "type": "string"}],
                "responses": {"200": {"description": "ok", "schema": {"$ref": "#/definitions/LabelList"}}},
            },
        },
    },
    "definitions": {
        "Sku": {"type": "string", "minLength": 1, "maxLength": 5},
        "LabelList": {"type": "array", "maxItems": 2, "items": {"$ref": "#/definitions/Label"}},
        "Label": {
            "type": "object",
            "required": ["text"],
            "properties": {"text": {"type": "string", "maxLength": 3}, "weight": {"type": "number", "minimum": 0, "exclusiveMinimum": True}},
        },
        "BoxRequest": {
            "type": "object",
            "required": ["skus"],
            "properties": {
                "skus": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"$ref": "#/definitions/Sku"}},
                "main": {"$ref": "#/definitions/Sku"},
                "label": {"$ref": "#/definitions/Label"},
                "attachments": {"type": "array", "maxLength": 5, "items": {"type": "string"}},
                "year": {"type": "integer", "pattern": "^[0-9]{4}$"},
            },
        },
        "BoxResponse": {
            "type": "object",
            "properties": {"name": {"type": "string", "maxLength": 2}, "label": {"$ref": "#/definitions/Label"}},
        },
    },
}
RELATIVE = "limited-api-model/limitedApi_2024-01-01.json"
_BOX = ["definitions", "BoxRequest", "properties"]


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    """Generate the fixture package once, import it, and drop it from sys.modules afterwards."""
    with imported_package(tmp_path_factory.mktemp("generated"), RELATIVE, FIXTURE) as package:
        yield package


def _client(generated: ModuleType, transport: RecordingTransport) -> Any:
    return generated.LimitedApiClient(transport)


def _put(generated: ModuleType, transport: RecordingTransport, **changes: object) -> object:
    models = models_of(generated)
    params: dict[str, object] = {"box_id": "B-1", "marketplace_ids": ["A1", "A2"], "body": models.BoxRequest(skus=["SKU1"])}
    return _client(generated, transport).put_box(**{**params, **changes})


@pytest.mark.os_agnostic
def test_request_models_name_their_limits_and_a_model_only_answers_carry_names_none(generated: ModuleType) -> None:
    models = models_of(generated)

    assert dict(models.BoxRequest.limits_in_requests__) == {
        "skus": Limits(min_items=1, items=Limits(min_length=1, max_length=5)),
        "main": Limits(min_length=1, max_length=5),
    }
    assert dict(models.Label.limits_in_requests__) == {"text": Limits(max_length=3), "weight": Limits(minimum=0, exclusive_minimum=True)}
    assert dict(models.BoxResponse.limits_in_requests__) == {}


@pytest.mark.os_agnostic
def test_a_request_inside_every_limit_is_sent(generated: ModuleType) -> None:
    models = models_of(generated)
    transport = RecordingTransport([answer(200, {})])
    body = models.BoxRequest(skus=["S1", "S2"], main="M", label=models.Label(text="abc", weight=0.5), attachments=["a"] * 6, year=26)

    _put(generated, transport, page_size=20, x_amzn_trace="T" * 8, body=body)

    sent = transport.requests[0]
    assert (sent.path, sent.query, sent.headers) == (
        "/limited/2024-01-01/boxes/B-1",
        (("marketplaceIds", "A1,A2"), ("pageSize", "20")),
        {"x-amzn-Trace": "TTTTTTTT"},
    )


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"box_id": "X-1"}, "putBox: 'boxId' must match the pattern '^B-[0-9]+$' (pattern ^B-[0-9]+$ in the model)"),
        ({"marketplace_ids": ["A1", "A2", "A3"]}, "putBox: 'marketplaceIds' must hold at most 2 items (maxItems 2 in the model)"),
        ({"marketplace_ids": ["A1", "LONG1"]}, "putBox: 'marketplaceIds'[1] must be at most 4 characters long (maxLength 4 in the model)"),
        ({"page_size": 0}, "putBox: 'pageSize' must be at least 1 (minimum 1 in the model)"),
        ({"x_amzn_trace": "T" * 9}, "putBox: 'x-amzn-Trace' must be at most 8 characters long (maxLength 8 in the model)"),
    ],
    ids=["path-pattern", "query-item-count", "query-item-length", "query-minimum", "header-length"],
)
def test_a_parameter_outside_its_limits_is_refused_and_nothing_sent(generated: ModuleType, changes: dict[str, object], message: str) -> None:
    transport = RecordingTransport([])

    with pytest.raises(RequestLimitError) as caught:
        _put(generated, transport, **changes)

    assert str(caught.value) == message
    assert transport.requests == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"skus": []}, "putBox: BoxRequest.skus must hold at least 1 item (minItems 1 in the model)"),
        ({"skus": ["S1", "SKU-12"]}, "putBox: BoxRequest.skus[1] must be at most 5 characters long (maxLength 5 in the model)"),
        ({"skus": ["S1"], "main": ""}, "putBox: BoxRequest.main must be at least 1 character long (minLength 1 in the model)"),
        ({"skus": ["S1"], "label": {"text": "abcd"}}, "putBox: Label.text must be at most 3 characters long (maxLength 3 in the model)"),
    ],
    ids=["min-items", "alias-item-length", "alias-length", "shared-model-field"],
)
def test_a_body_field_outside_its_limits_is_refused_and_nothing_sent(generated: ModuleType, body: dict[str, object], message: str) -> None:
    transport = RecordingTransport([])

    with pytest.raises(RequestLimitError) as caught:
        _put(generated, transport, body=models_of(generated).BoxRequest.model_validate(body))

    assert str(caught.value) == message
    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_body_that_is_a_limited_list_is_counted_as_the_body(generated: ModuleType) -> None:
    models = models_of(generated)
    transport = RecordingTransport([])

    with pytest.raises(RequestLimitError, match=r"^postLabels: body must hold at most 2 items \(maxItems 2 in the model\)$"):
        _client(generated, transport).post_labels(body=[models.Label(text="a")] * 3)

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_an_answer_outside_the_limits_decodes(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {"name": "far too long", "label": {"text": "longer than three", "weight": -1}})])

    decoded = _put(generated, transport)

    assert decoded == models_of(generated).BoxResponse.model_validate({"name": "far too long", "label": {"text": "longer than three", "weight": -1}})


@pytest.mark.os_agnostic
def test_limits_reach_the_docstrings_and_the_raises_section_names_the_refusal(generated: ModuleType) -> None:
    put_doc = " ".join((generated.LimitedApiClient.put_box.__doc__ or "").split())
    get_doc = " ".join((generated.LimitedApiClient.get_labels.__doc__ or "").split())
    main_doc = " ".join((models_of(generated).BoxRequest.model_fields["main"].description or "").split())

    assert "a value outside a limit the model declares (a RequestLimitError)" in put_doc
    assert "RequestLimitError" not in get_doc
    assert main_doc == "Limits in the model: at least 1 character; at most 5 characters."
    # The keywords that apply to nothing there stay out of the docs too.
    assert [models_of(generated).BoxRequest.model_fields[name].description for name in ("attachments", "year")] == [None, None]


@pytest.mark.os_agnostic
def test_a_keyword_on_a_kind_it_does_not_apply_to_is_left_out_and_reported(tmp_path: Path) -> None:
    package = build_file(write_fixture(tmp_path, RELATIVE, FIXTURE), RELATIVE, commit="0" * 40)

    assert package.report.ignored_limits == [
        "limitedApi_2024-01-01.json#/definitions/BoxRequest/properties/attachments: maxLength does not apply to a list",
        "limitedApi_2024-01-01.json#/definitions/BoxRequest/properties/year: pattern does not apply to a number",
    ]
    assert "  ignored limit: limitedApi_2024-01-01.json#/definitions/BoxRequest/properties/year: pattern does not apply to a number" in package.report.lines()


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        ([*_BOX, "main"], {"type": "string", "pattern": "^(?=S)S[0-9]$"}, "does not compile in the client's regex engine"),
        ([*_BOX, "tags"], {"type": "object", "additionalProperties": {"type": "string", "maxLength": 3}}, "limits on the values of a map"),
        ([*_BOX, "main"], {"type": "string", "maxLength": "5"}, "maxLength with the value '5'"),
        ([*_BOX, "main"], {"type": "string", "minLength": -1}, "minLength with the value -1"),
    ],
    ids=["look-ahead-in-a-request", "map-values", "length-as-text", "negative-length"],
)
def test_a_limit_the_client_cannot_check_is_refused(tmp_path: Path, path: list[str | int], value: object, reason: str) -> None:
    with pytest.raises(UnhandledConstructError, match=reason):
        build_file(write_fixture(tmp_path, RELATIVE, variant(FIXTURE, path, value)), RELATIVE, commit="0" * 40)


@pytest.mark.os_agnostic
def test_a_look_ahead_pattern_only_answers_carry_is_documented_and_not_refused(tmp_path: Path) -> None:
    document = copy.deepcopy(FIXTURE)
    document["definitions"]["BoxResponse"]["properties"]["name"] = {"type": "string", "pattern": "^(?=N)N[0-9]$"}

    package = build_file(write_fixture(tmp_path, RELATIVE, document), RELATIVE, commit="0" * 40)

    assert "matching the pattern ``^(?=N)N[0-9]$``" in package.modules["models.py"]
