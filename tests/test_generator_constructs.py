"""The generator, run end to end on a small Swagger file holding one of each handled construct.

The fixture file is generated into a temporary package, imported, and exercised: models decode
and refuse what they should, the client builds the requests the model describes and follows its
next-page token. The client talks to a recording transport, a real implementation of the
``OperationTransport`` port, so no generated code is patched.
"""

from __future__ import annotations

import json
import re
import warnings
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from generate import UnhandledConstructError, generate_file
from generator_harness import RecordingTransport, answer, imported_package, models_of, variant, write_fixture
from pydantic import ValidationError

from lib_amazon_api.apis.orders_v0 import OrdersV0Client
from lib_amazon_api.apis.vendor_orders_v1.models import OrderAcknowledgement
from lib_amazon_api.domain.rate_limit import RateSource

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from types import ModuleType

RATE_TABLE = "List the things.\n\n**Usage Plan:**\n\n| Rate (requests per second) | Burst |\n| ---- | ---- |\n| 1 | 5 |\n"
FIXTURE: dict[str, Any] = {
    "swagger": "2.0",
    "info": {"title": "Fixture API", "version": "2024-01-01", "description": "A fixture."},
    "host": "sellingpartnerapi-na.amazon.com",
    "schemes": ["https"],
    "consumes": ["application/json"],
    "produces": ["application/json"],
    "paths": {
        "/fixture/2024-01-01/things": {
            "get": {
                "operationId": "listThings",
                "description": RATE_TABLE,
                "parameters": [
                    {"name": "marketplaceIds", "in": "query", "required": True, "type": "array", "items": {"type": "string"}, "collectionFormat": "csv"},
                    {"name": "tags", "in": "query", "type": "array", "items": {"type": "string"}, "collectionFormat": "multi"},
                    {"name": "type", "in": "query", "type": "string", "enum": ["SMALL", "LARGE"]},
                    {"name": "since", "in": "query", "type": "string", "format": "date-time"},
                    {"name": "nextToken", "in": "query", "type": "string"},
                    {"name": "x-amzn-Trace", "in": "header", "type": "string"},
                ],
                "responses": {
                    "200": {"description": "ok", "schema": {"$ref": "#/definitions/ListThingsResponse"}},
                    "400": {"description": "bad", "schema": {"$ref": "#/definitions/ErrorList"}},
                },
            },
            "post": {
                "operationId": "createThing",
                "description": "Create a thing; the model states no rate.",
                "parameters": [{"name": "body", "in": "body", "required": True, "schema": {"$ref": "#/definitions/CreateThingRequest"}}],
                "responses": {"201": {"description": "made", "schema": {"$ref": "#/definitions/Thing"}}},
            },
        },
        "/fixture/2024-01-01/things/{thingId}": {
            "delete": {
                "operationId": "deleteThing",
                "description": "Delete a thing.",
                "deprecated": True,
                "parameters": [{"name": "thingId", "in": "path", "required": True, "type": "string"}],
                "responses": {"204": {"description": "gone"}},
            },
        },
    },
    "definitions": {
        "ListThingsResponse": {
            "type": "object",
            "properties": {
                "payload": {
                    "type": "object",
                    "properties": {"things": {"$ref": "#/definitions/ThingList"}, "nextToken": {"type": "string"}},
                },
            },
        },
        "ThingList": {"type": "array", "items": {"$ref": "#/definitions/Thing"}},
        "Thing": {
            "type": "object",
            "required": ["id"],
            "properties": {
                "id": {"type": "string"},
                "type": {
                    "type": "string",
                    "enum": ["SMALL", "LARGE"],
                    "x-docgen-enum-table-extension": [{"value": "SMALL", "description": "A small one."}, {"value": "LARGE", "description": "A large one."}],
                },
                "createdAt": {"type": "string", "format": "date-time"},
                "parent": {"$ref": "#/definitions/Thing"},
                "attributes": {"type": "object", "additionalProperties": True},
                "counts": {"type": "object", "additionalProperties": {"type": "integer"}},
            },
        },
        "ThingBase": {"type": "object", "properties": {"color": {"$ref": "#/definitions/Color"}}},
        "CreateThingRequest": {
            "allOf": [
                {"$ref": "#/definitions/ThingBase"},
                {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}},
            ],
        },
        "Color": {"type": "string", "enum": ["red", "2D"]},
        "ErrorList": {"type": "object", "properties": {"errors": {"type": "array", "items": {"$ref": "#/definitions/Error"}}}},
        "Error": {
            "type": "object",
            "required": ["code", "message"],
            "properties": {"code": {"type": "string"}, "message": {"type": "string"}, "details": {"type": "string"}},
        },
    },
}
RELATIVE = "fixture-api-model/fixtureApi_2024-01-01.json"


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    """Generate the fixture package once, import it, and drop it from sys.modules afterwards."""
    with imported_package(tmp_path_factory.mktemp("generated"), RELATIVE, FIXTURE) as package:
        yield package


def _client(generated: ModuleType, transport: RecordingTransport) -> Any:
    return generated.FixtureApiClient(transport)


@pytest.mark.os_agnostic
def test_the_package_name_and_client_class_come_from_the_file_and_version(generated: ModuleType) -> None:
    assert generated.__name__ == "fixture_api_2024_01_01"
    assert generated.__all__ == ["FixtureApiClient"]


@pytest.mark.os_agnostic
def test_a_response_model_keeps_unknown_fields_and_unknown_enum_values(generated: ModuleType) -> None:
    models = models_of(generated)

    thing = models.Thing.model_validate({"id": "1", "type": "MEDIUM", "addedLater": 3})

    assert thing.type_ == "MEDIUM"
    assert thing.model_extra == {"addedLater": 3}


@pytest.mark.os_agnostic
def test_a_response_model_decodes_an_answer_without_its_required_field(generated: ModuleType) -> None:
    models = models_of(generated)

    thing = models.Thing.model_validate({"type": "SMALL"})

    assert thing.id_ is None
    assert "Required in the model" in (models.Thing.model_fields["id_"].description or "")


@pytest.mark.os_agnostic
def test_a_request_model_still_needs_its_required_field(generated: ModuleType) -> None:
    models = models_of(generated)

    with pytest.raises(ValidationError, match="name"):
        models.CreateThingRequest(color=models.Color.RED)
    assert "Required in the model" not in (models.CreateThingRequest.model_fields["name"].description or "")


@pytest.mark.os_agnostic
def test_a_known_enum_value_decodes_to_the_member(generated: ModuleType) -> None:
    models = models_of(generated)

    thing = models.Thing.model_validate({"id": "1", "type": "SMALL"})

    assert thing.type_ is models.ThingType.SMALL


@pytest.mark.os_agnostic
def test_renamed_fields_read_and_write_the_wire_name(generated: ModuleType) -> None:
    models = models_of(generated)

    thing = models.Thing.model_validate({"id": "1", "type": "SMALL", "createdAt": "2024-01-02T03:04:05Z"})

    assert thing.created_at.year == 2024
    assert set(thing.model_dump(mode="json", exclude_none=True)) == {"id", "type", "createdAt"}


@pytest.mark.os_agnostic
def test_a_response_date_time_reads_amazons_form_and_dumps_iso(generated: ModuleType) -> None:
    models = models_of(generated)

    thing = models.Thing.model_validate({"id": "1", "createdAt": "Mon Oct 28 18:49:32 UTC 2019"})

    assert thing.created_at == datetime(2019, 10, 28, 18, 49, 32, tzinfo=UTC)
    assert thing.model_dump(mode="json", exclude_none=True)["createdAt"] == "2019-10-28T18:49:32Z"


@pytest.mark.os_agnostic
def test_a_request_date_time_still_takes_iso_only() -> None:
    fields: dict[str, object] = {"purchaseOrderNumber": "1", "sellingParty": {"partyId": "P"}, "items": []}

    acknowledgement = OrderAcknowledgement.model_validate({**fields, "acknowledgementDate": "2019-10-28T18:49:32Z"})

    assert acknowledgement.acknowledgement_date == datetime(2019, 10, 28, 18, 49, 32, tzinfo=UTC)
    with pytest.raises(ValidationError, match="acknowledgementDate"):
        OrderAcknowledgement.model_validate({**fields, "acknowledgementDate": "Mon Oct 28 18:49:32 UTC 2019"})


@pytest.mark.os_agnostic
def test_a_recursive_reference_decodes_a_chain(generated: ModuleType) -> None:
    models = models_of(generated)

    thing = models.Thing.model_validate({"id": "1", "parent": {"id": "2", "parent": {"id": "3"}}})

    assert thing.parent.parent.id_ == "3"


@pytest.mark.os_agnostic
def test_maps_take_free_values_or_typed_values(generated: ModuleType) -> None:
    models = models_of(generated)

    thing = models.Thing.model_validate({"id": "1", "attributes": {"a": [1, {"b": None}]}, "counts": {"x": 2}})

    assert thing.attributes == {"a": [1, {"b": None}]}
    with pytest.raises(ValidationError):
        models.Thing.model_validate({"id": "1", "counts": {"x": "many"}})


@pytest.mark.os_agnostic
def test_a_request_model_merges_all_of_and_refuses_unknown_fields(generated: ModuleType) -> None:
    models = models_of(generated)

    request = models.CreateThingRequest(name="n", color=models.Color.RED)

    assert request.model_dump(mode="json", exclude_none=True) == {"name": "n", "color": "red"}
    with pytest.raises(ValidationError, match="extra"):
        models.CreateThingRequest(name="n", shade="dark")


@pytest.mark.os_agnostic
def test_a_request_model_enum_is_strict(generated: ModuleType) -> None:
    models = models_of(generated)

    with pytest.raises(ValidationError):
        models.CreateThingRequest(name="n", color="blue")


@pytest.mark.os_agnostic
def test_an_enum_value_that_is_no_identifier_gets_a_spelled_member(generated: ModuleType) -> None:
    assert models_of(generated).Color.VALUE_2_D.value == "2D"


@pytest.mark.os_agnostic
def test_the_call_carries_each_parameter_where_the_model_puts_it(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {"payload": {"things": [{"id": "1"}]}})])

    page = _client(generated, transport).list_things(marketplace_ids=["A", "B"], tags=["t1", "t2"], type_="SMALL", x_amzn_trace="tr")

    request = transport.requests[0]
    assert page.payload.things[0].id_ == "1"
    assert request.query == (("marketplaceIds", "A,B"), ("tags", "t1"), ("tags", "t2"), ("type", "SMALL"))
    assert request.headers == {"x-amzn-Trace": "tr"}
    assert (request.spec.method, request.path) == ("GET", "/fixture/2024-01-01/things")


@pytest.mark.os_agnostic
def test_a_path_parameter_is_percent_encoded(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204)])

    with pytest.warns(DeprecationWarning, match="deleteThing"):
        result = _client(generated, transport).delete_thing(thing_id="a/b c")

    assert result is None
    assert transport.requests[0].path == "/fixture/2024-01-01/things/a%2Fb%20c"


@pytest.mark.os_agnostic
def test_a_body_parameter_is_sent_as_json_by_wire_name(generated: ModuleType) -> None:
    models = models_of(generated)
    transport = RecordingTransport([answer(201, {"id": "9"})])

    thing = _client(generated, transport).create_thing(body=models.CreateThingRequest(name="n"))

    assert thing.id_ == "9"
    assert json.loads(transport.requests[0].body or b"") == {"name": "n"}


@pytest.mark.os_agnostic
def test_the_rate_the_transport_receives_comes_from_the_table_or_the_default(generated: ModuleType) -> None:
    models = models_of(generated)
    transport = RecordingTransport([answer(200, {}), answer(201, {"id": "9"})])
    client = _client(generated, transport)

    client.list_things(marketplace_ids=["A"])
    client.create_thing(body=models.CreateThingRequest(name="n"))
    listed, created = (request.spec.rate_limit for request in transport.requests)

    assert (listed.rate, listed.burst, listed.source) == (1.0, 5, RateSource.MODEL)
    assert (created.rate, created.burst, created.source) == (0.5, 1, RateSource.DEFAULT)


@pytest.mark.os_agnostic
def test_an_unknown_or_missing_keyword_is_refused_before_sending(generated: ModuleType) -> None:
    transport = RecordingTransport([])
    client = _client(generated, transport)

    with pytest.raises(TypeError, match="unexpected"):
        client.list_things(marketplace_ids=["A"], colour="red")
    with pytest.raises(TypeError, match="marketplace_ids"):
        client.list_things()
    assert transport.requests == []


@pytest.mark.os_agnostic
def test_pages_follow_the_next_token_through_an_optional_parent(generated: ModuleType) -> None:
    transport = RecordingTransport(
        [
            answer(200, {"payload": {"things": [{"id": "1"}], "nextToken": "t2"}}),
            answer(200, {"payload": {"things": [{"id": "2"}], "nextToken": "t3"}}),
            answer(200, {"payload": {"things": [{"id": "3"}]}}),
        ],
    )

    pages = list(_client(generated, transport).iter_list_things_pages(marketplace_ids=["A"]))

    assert [page.payload.things[0].id_ for page in pages] == ["1", "2", "3"]
    assert [dict(request.query).get("nextToken") for request in transport.requests] == [None, "t2", "t3"]


@pytest.mark.os_agnostic
def test_pages_stop_when_the_parent_of_the_token_is_absent(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {})])

    pages = list(_client(generated, transport).iter_list_things_pages(marketplace_ids=["A"]))

    assert len(pages) == 1


@pytest.mark.os_agnostic
def test_pages_stop_when_the_same_token_comes_back(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {"payload": {"nextToken": "t"}}), answer(200, {"payload": {"nextToken": "t"}})])

    pages = list(_client(generated, transport).iter_list_things_pages(marketplace_ids=["A"]))

    assert len(pages) == 2


def _variant(path: list[str | int], value: object) -> dict[str, Any]:
    return variant(FIXTURE, path, value)


_THING_PROPS = ["definitions", "Thing", "properties"]
_LIST_OP = ["paths", "/fixture/2024-01-01/things", "get"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        ([*_THING_PROPS, "weight"], {"type": "number", "format": "decimal"}, "unhandled type 'number' with format 'decimal'"),
        ([*_THING_PROPS, "kind"], {"type": "string", "discriminator": "x"}, "unhandled keyword"),
        ([*_THING_PROPS, "mode"], {"type": "integer", "enum": [1, 2]}, "not all strings"),
        ([*_THING_PROPS, "bag"], {"type": "object", "additionalProperties": False}, "neither properties nor additionalProperties"),
        ([*_THING_PROPS, "other"], {"$ref": "#/definitions/Missing"}, "missing definition"),
        (["produces"], ["application/xml"], "unhandled media type"),
        ([*_LIST_OP, "responses", "202"], {"description": "x", "schema": {"$ref": "#/definitions/ErrorList"}}, "pages and answers in more than one shape"),
        ([*_LIST_OP, "parameters", 1, "collectionFormat"], "pipes", "unhandled collectionFormat 'pipes'"),
        ([*_LIST_OP, "description"], "| Rate (requests per second) | Burst | Notes |\n|---|---|---|\n| 1 | 2 | x |", "none of the known forms"),
        ([*_LIST_OP, "parameters", 4, "in"], "cookie", "unhandled parameter location"),
    ],
)
def test_an_unhandled_construct_is_refused_with_its_place(tmp_path: Path, path: list[str | int], value: object, reason: str) -> None:
    spec_models = write_fixture(tmp_path, RELATIVE, _variant(path, value))

    with pytest.raises(UnhandledConstructError, match=re.escape(reason)) as caught:
        generate_file(spec_models, RELATIVE, commit="0" * 40)

    assert "fixtureApi_2024-01-01.json" in str(caught.value)


@pytest.mark.os_agnostic
def test_a_non_swagger_2_document_is_refused(tmp_path: Path) -> None:
    spec_models = write_fixture(tmp_path, RELATIVE, _variant(["swagger"], "3.0"))

    with pytest.raises(UnhandledConstructError, match=r"Swagger 2\.0"):
        generate_file(spec_models, RELATIVE, commit="0" * 40)


def _orders_client(transport: RecordingTransport) -> OrdersV0Client:
    return OrdersV0Client(transport)


def _deprecation_warnings(caught: list[warnings.WarningMessage]) -> list[tuple[str, str]]:
    return [(str(item.message), item.filename) for item in caught if issubclass(item.category, DeprecationWarning)]


@pytest.mark.os_agnostic
def test_a_deprecated_operation_warns_the_line_that_called_it() -> None:
    transport = RecordingTransport(answers=[answer(200, {"payload": {"Orders": []}})])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _orders_client(transport).get_orders(marketplace_ids=["A1PA6795UKMFR9"])

    assert _deprecation_warnings(caught) == [("getOrders is deprecated in the model", __file__)]


@pytest.mark.os_agnostic
def test_a_deprecated_operation_s_pager_warns_its_caller_once_whatever_the_page_count() -> None:
    first = answer(200, {"payload": {"Orders": [], "NextToken": "PAGE-2"}})
    transport = RecordingTransport(answers=[first, answer(200, {"payload": {"Orders": []}})])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        pages = list(_orders_client(transport).iter_get_orders_pages(marketplace_ids=["A1PA6795UKMFR9"]))

    assert len(pages) == 2
    assert _deprecation_warnings(caught) == [("getOrders is deprecated in the model", __file__)]


@pytest.mark.os_agnostic
def test_spec_text_in_the_package_docstring_is_escaped(tmp_path: Path) -> None:
    title = 'Fixture """quoted""" API \\ ' + chr(0x2013) + " " + chr(0xE9)
    document = _variant(["info", "title"], title)

    # Another file name than the module fixture's, so another package: that one stays imported.
    with imported_package(tmp_path, "fixture-api-model/titledApi_2024-01-01.json", document) as package:
        source = (tmp_path / "out" / package.__name__ / "__init__.py").read_text(encoding="utf-8")

        assert (package.__doc__ or "").startswith('Fixture """quoted""" API \\ - ' + chr(0xE9) + ", version 2024-01-01")
    assert source.isascii()


@pytest.mark.os_agnostic
def test_the_limits_the_model_states_reach_the_parameter_and_field_docs(tmp_path: Path) -> None:
    document = _variant([*_LIST_OP, "parameters", 0, "maxItems"], 1)
    document["paths"]["/fixture/2024-01-01/things"]["get"]["parameters"][0]["items"]["maxLength"] = 13
    document["definitions"]["Thing"]["properties"]["id"].update({"minLength": 1, "maxLength": 40})

    with imported_package(tmp_path, "fixture-api-model/limitedApi_2024-01-01.json", document) as package:
        method_doc = " ".join((package.LimitedApiClient.list_things.__doc__ or "").split())
        models_source = " ".join((tmp_path / "out" / package.__name__ / "models.py").read_text(encoding="utf-8").split())

    assert "``marketplace_ids`` (required): Limits in the model: at most 1 item; each item at most 13 characters." in method_doc
    assert "Limits in the model: at least 1 character; at most 40 characters." in models_source
