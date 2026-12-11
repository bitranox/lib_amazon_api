"""The generator on the constructs Amazon's models hold beyond plain Swagger 2.0.

Each construct below occurs in at least one of the 73 model files (docs/systemdesign/sp-api-facts.md,
section 7, and the generator's own comments name where): a greedy path parameter, several 2xx
answers, a 2xx answer without a body beside one with a body, ``application/hal+json``, a
sandbox-only path item, misspelt and misplaced formats, a number with an integer format, an
allOf whose parts type one property differently, an inline class whose name a definition holds,
names the generated module cannot use as they are, and a description ending in a quote. The
fixture is generated, imported and exercised like the real packages.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from generate import UnhandledConstructError, generate_file
from generator_harness import RecordingTransport, answer, imported_package, write_fixture
from pydantic import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType

RELATIVE = "quirks-api-model/quirksApi_2024-02-01.json"
_ROOT = "/quirks/2024-02-01"
_ERRORS = {"400": {"description": "bad", "schema": {"$ref": "#/definitions/ErrorList"}}}
FIXTURE: dict[str, Any] = {
    "swagger": "2.0",
    "info": {"title": "Quirks API", "version": "2024-02-01"},
    "consumes": ["application/json"],
    "produces": ["application/json"],
    "paths": {
        f"{_ROOT}/uploadDestinations/{{resource}}": {
            "post": {
                "operationId": "createUploadDestination",
                "parameters": [{"name": "resource", "in": "path", "required": True, "type": "string", "x-amazon-spds-greedy-path-parameter": True}],
                "responses": {"201": {"description": "made", "schema": {"$ref": "#/definitions/UploadDestination"}}, **_ERRORS},
            },
        },
        f"{_ROOT}/orders": {
            "post": {
                "operationId": "createOrder",
                "parameters": [{"name": "body", "in": "body", "required": True, "schema": {"$ref": "#/definitions/CreateOrderRequest"}}],
                "responses": {
                    "200": {"description": "done", "schema": {"$ref": "#/definitions/CreatedOrder"}},
                    "202": {"description": "accepted", "schema": {"$ref": "#/definitions/AcceptedOrder"}},
                    **_ERRORS,
                },
            },
        },
        f"{_ROOT}/topics": {
            "get": {
                "operationId": "getTopics",
                "parameters": [
                    {"name": "includeDetails", "in": "query", "type": "string", "format": "boolean"},
                    {"name": "countryCode", "in": "query", "type": "string", "format": "[A-Z]{2}"},
                ],
                "responses": {"200": {"description": "found", "schema": {"$ref": "#/definitions/Topics"}}, "204": {"description": "none"}, **_ERRORS},
            },
        },
        f"{_ROOT}/messages": {
            "get": {
                "operationId": "getMessagingActions",
                "produces": ["application/hal+json"],
                "responses": {"200": {"description": "actions", "schema": {"$ref": "#/definitions/HalResponse"}}, **_ERRORS},
            },
        },
        f"{_ROOT}/sandboxThings": {
            "x-amzn-api-sandbox-only": True,
            "post": {"operationId": "createSandboxThing", "responses": {"204": {"description": "made"}, **_ERRORS}},
        },
        f"{_ROOT}/archive": {
            "post": {"operationId": "archiveThing", "responses": {"204": {"description": "done", "schema": {"$ref": "#/definitions/ErrorList"}}, **_ERRORS}},
        },
        f"{_ROOT}/blobs/{{blobId}}": {
            "parameters": [
                {"name": "blobId", "in": "path", "required": True, "type": "string"},
                {"name": "mode", "in": "query", "type": "string"},
            ],
            "get": {
                "operationId": "getBlob",
                "x-amzn-api-sandbox-only": True,
                "parameters": [{"$ref": "#/parameters/MarketplaceId"}, {"name": "mode", "in": "query", "type": "integer"}],
                "responses": {"200": {"description": "found", "schema": {"$ref": "#/definitions/Blob"}}, **_ERRORS},
            },
        },
        f"{_ROOT}/addresses": {
            "post": {
                "operationId": "setAddress",
                "parameters": [{"name": "body", "in": "body", "required": True, "schema": {"$ref": "#/definitions/SetAddressRequest"}}],
                "responses": {"200": {"description": "stored", "schema": {"$ref": "#/definitions/Address"}}, **_ERRORS},
            },
            "put": {
                "operationId": "replaceAddresses",
                "parameters": [{"name": "body", "in": "body", "required": True, "schema": {"type": "array", "items": {"$ref": "#/definitions/Address"}}}],
                "responses": {"204": {"description": "replaced"}, **_ERRORS},
            },
        },
        f"{_ROOT}/contexts": {
            "get": {
                "operationId": "getContext",
                "responses": {"200": {"description": "found", "schema": {"$ref": "#/definitions/Context"}}, **_ERRORS},
            },
        },
    },
    "parameters": {"MarketplaceId": {"name": "marketplaceId", "in": "query", "required": True, "type": "string"}},
    "responses": {},
    "definitions": {
        "Blob": {
            "type": "object",
            "properties": {"content": {"type": "string", "format": "byte"}, "kind": {"enum": ["RAW", "ZIP"]}},
        },
        "UploadDestination": {"type": "object", "properties": {"uploadDestinationId": {"type": "string"}}},
        "CreateOrderRequest": {"type": "object", "required": ["sku"], "properties": {"sku": {"type": "string"}}},
        "CreatedOrder": {
            "type": "object",
            "required": ["orderId"],
            "properties": {
                "orderId": {"type": "string"},
                "placedAt": {"type": "string", "format": "dateTime"},
                "weight": {"type": "number", "format": "int64"},
                "grade": {"$ref": "#/definitions/Grade"},
                "warning": {"$ref": "#/definitions/Warning"},
            },
        },
        "AcceptedOrder": {"type": "object", "required": ["orderId", "status"], "properties": {"orderId": {"type": "string"}, "status": {"type": "string"}}},
        "Topics": {
            "type": "object",
            "properties": {
                "state": {"type": "string", "enum": ["OPEN", "CLOSED"]},
                "overallState": {"$ref": "#/definitions/TopicsState"},
            },
        },
        "TopicsState": {"type": "string", "enum": ["GOOD", "BAD"]},
        "Grade": {"type": "string", "enum": ["I", "O", "A"]},
        "Warning": {"type": "object", "properties": {"text": {"type": "string", "description": 'Shown as "advice"'}}},
        "LinkObject": {"type": "object", "required": ["href"], "properties": {"href": {"type": "string"}}},
        "HalResponse": {
            "type": "object",
            "properties": {
                "_links": {"type": "object", "required": ["self"], "properties": {"self": {"$ref": "#/definitions/LinkObject"}}},
                "_embedded": {"type": "object", "properties": {"actions": {"type": "array", "items": {"$ref": "#/definitions/LinkObject"}}}},
            },
        },
        "StoreContext": {"type": "object", "properties": {"storeName": {"type": "string"}}},
        "BusinessContext": {"type": "object", "properties": {"storeName": {"type": "string", "enum": ["AMAZON_HAUL"]}}},
        "Context": {
            "allOf": [
                {"type": "object", "required": ["contextType"], "properties": {"contextType": {"type": "string"}}},
                {"$ref": "#/definitions/StoreContext"},
                {"$ref": "#/definitions/BusinessContext"},
            ],
        },
        "ErrorList": {"type": "object", "properties": {"errors": {"type": "array", "items": {"type": "string"}}}},
        "AddressKind": {"type": "string", "enum": ["HOME", "WORK"]},
        "Note": {"type": "object", "properties": {"text": {"type": "string"}}, "additionalProperties": True},
        "Address": {
            "type": "object",
            "required": ["name", "addressLine1"],
            "properties": {
                "name": {"type": "string"},
                "addressLine1": {"type": "string"},
                "city": {"type": "string"},
                "kind": {"$ref": "#/definitions/AddressKind"},
                "usedAs": {"type": "array", "items": {"$ref": "#/definitions/AddressKind"}},
                "kindByDay": {"type": "object", "additionalProperties": {"$ref": "#/definitions/AddressKind"}},
                "note": {"$ref": "#/definitions/Note"},
            },
        },
        "SetAddressRequest": {"type": "object", "required": ["address"], "properties": {"address": {"$ref": "#/definitions/Address"}}},
    },
}


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ModuleType]:
    """Generate the fixture package once, import it, and drop it from sys.modules afterwards."""
    with imported_package(tmp_path_factory.mktemp("quirks"), RELATIVE, FIXTURE) as package:
        yield package


def _models(generated: ModuleType) -> Any:
    return sys.modules[f"{generated.__name__}.models"]


def _client(generated: ModuleType, transport: RecordingTransport) -> Any:
    return generated.QuirksApiClient(transport)


def _param_lines(generated: ModuleType, params_class: str) -> list[str]:
    """Return the ``name: type`` lines of a generated parameter class, as written in its source.

    The annotations are what a type checker holds a caller to; at run time the client does not
    check value types, so the source is where a wrong parameter type shows.
    """
    client_file = sys.modules[f"{generated.__name__}.client"].__file__
    assert client_file is not None
    source = Path(client_file).read_text(encoding="utf-8")
    body = source.split(f"class {params_class}(TypedDict):", 1)[1].split("\nclass ", 1)[0]
    return [line.strip() for line in body.splitlines() if ": " in line]


@pytest.mark.os_agnostic
def test_a_greedy_path_parameter_keeps_its_slashes_and_drops_a_leading_one(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(201, {"uploadDestinationId": "u1"})])

    made = _client(generated, transport).create_upload_destination(resource="/messaging/v1/orders/123-1/messages/a b")

    assert made.upload_destination_id == "u1"
    assert transport.requests[0].path == f"{_ROOT}/uploadDestinations/messaging/v1/orders/123-1/messages/a%20b"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("resource", ["messaging/../reports", "a//b", "./a", ""])
def test_a_greedy_path_refuses_segments_that_change_the_resource(generated: ModuleType, resource: str) -> None:
    transport = RecordingTransport([])

    with pytest.raises(ValueError, match="without empty"):
        _client(generated, transport).create_upload_destination(resource=resource)

    assert transport.requests == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("status", "body", "kind"), [(200, {"orderId": "o1"}, "CreatedOrder"), (202, {"orderId": "o1", "status": "PENDING"}, "AcceptedOrder")])
def test_several_2xx_answers_decode_by_status(generated: ModuleType, status: int, body: dict[str, Any], kind: str) -> None:
    models = _models(generated)
    transport = RecordingTransport([answer(status, body)])

    result = _client(generated, transport).create_order(body=models.CreateOrderRequest(sku="s"))

    assert type(result) is getattr(models, kind)
    assert result.model_dump(mode="json", exclude_none=True) == body


@pytest.mark.os_agnostic
def test_path_item_and_file_level_parameters_reach_the_call_and_the_operation_s_own_wins(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {"content": "AAEC", "kind": "ZIP"})])

    blob = _client(generated, transport).get_blob(blob_id="b 1", marketplace_id="M1", mode=2)

    sent = transport.requests[0]
    assert (sent.path, sent.query) == (f"{_ROOT}/blobs/b%201", (("marketplaceId", "M1"), ("mode", "2")))
    assert sent.spec.sandbox_only is True
    assert (blob.content, blob.kind) == ("AAEC", "ZIP")


@pytest.mark.os_agnostic
def test_the_operation_s_parameter_type_replaces_the_path_item_s(generated: ModuleType) -> None:
    assert _param_lines(generated, "GetBlobParams") == ["blob_id: str", "marketplace_id: str", "mode: NotRequired[int]"]


@pytest.mark.os_agnostic
def test_a_byte_string_stays_text_and_an_enum_without_a_type_is_a_string_enum(generated: ModuleType) -> None:
    models = _models(generated)

    blob = models.Blob.model_validate({"content": "AAEC", "kind": "TAR"})

    assert blob.content == "AAEC"
    assert [member.value for member in models.BlobKind] == ["RAW", "ZIP"]
    assert blob.kind == "TAR"


@pytest.mark.os_agnostic
def test_a_204_answer_returns_none_even_where_the_model_gives_it_a_schema(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204)])

    assert _client(generated, transport).archive_thing() is None


@pytest.mark.os_agnostic
def test_a_2xx_answer_without_a_schema_returns_none_beside_one_with_a_body(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204), answer(200, {"state": "OPEN"})])
    client = _client(generated, transport)

    assert client.get_topics() is None
    assert client.get_topics().state is _models(generated).TopicsStateInline.OPEN


@pytest.mark.os_agnostic
def test_a_string_boolean_parameter_takes_a_bool_and_sends_true_or_false(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204), answer(204)])
    client = _client(generated, transport)

    client.get_topics(include_details=True, country_code="DE")
    client.get_topics(include_details=False)

    assert _param_lines(generated, "GetTopicsParams") == ["include_details: NotRequired[bool]", "country_code: NotRequired[str]"]
    assert [request.query for request in transport.requests] == [(("includeDetails", "true"), ("countryCode", "DE")), (("includeDetails", "false"),)]


@pytest.mark.os_agnostic
def test_a_hal_answer_asks_for_hal_json_and_reads_links_and_embedded(generated: ModuleType) -> None:
    body = {"_links": {"self": {"href": "/messages"}}, "_embedded": {"actions": [{"href": "/a"}]}}
    transport = RecordingTransport([answer(200, body)])

    result = _client(generated, transport).get_messaging_actions()

    assert transport.requests[0].spec.accept == "application/hal+json"
    assert result.links.self_.href == "/messages"
    assert result.model_dump(mode="json", exclude_none=True) == body


@pytest.mark.os_agnostic
def test_a_json_operation_keeps_the_json_accept_header(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204)])

    _client(generated, transport).get_topics()

    assert transport.requests[0].spec.accept == "application/json"


@pytest.mark.os_agnostic
def test_sandbox_only_on_the_path_item_marks_its_operations(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204), answer(204)])
    client = _client(generated, transport)

    client.create_sandbox_thing()
    client.get_topics()

    assert [request.spec.sandbox_only for request in transport.requests] == [True, False]


@pytest.mark.os_agnostic
def test_misspelt_date_time_and_integer_formatted_numbers_get_their_type(generated: ModuleType) -> None:
    order = _models(generated).CreatedOrder.model_validate({"orderId": "o", "placedAt": "2024-02-01T10:00:00Z", "weight": 1.5})

    assert order.placed_at == dt.datetime(2024, 2, 1, 10, tzinfo=dt.UTC)
    assert order.weight == 1.5


@pytest.mark.os_agnostic
def test_an_inline_class_never_takes_the_name_of_a_definition(generated: ModuleType) -> None:
    models = _models(generated)

    topics = models.Topics.model_validate({"state": "CLOSED", "overallState": "GOOD"})

    assert topics.state is models.TopicsStateInline.CLOSED
    assert topics.overall_state is models.TopicsState.GOOD


@pytest.mark.os_agnostic
def test_names_the_module_cannot_use_as_they_are_get_a_suffix(generated: ModuleType) -> None:
    models = _models(generated)

    assert [member.name for member in models.Grade] == ["I_", "O_", "A"]
    assert models.WarningModel.model_validate({"text": "t"}).text == "t"
    assert not hasattr(models, "Warning")


@pytest.mark.os_agnostic
def test_a_description_ending_in_a_quote_stays_whole(generated: ModuleType) -> None:
    assert _models(generated).WarningModel.model_fields["text"].description == 'Shown as "advice"'


@pytest.mark.os_agnostic
@pytest.mark.parametrize("store", ["AMAZON_HAUL", "Store 1"])
def test_an_all_of_typing_one_property_as_text_and_as_enum_takes_any_text(generated: ModuleType, store: str) -> None:
    context = _models(generated).Context.model_validate({"contextType": "x", "storeName": store})

    assert context.store_name == store
    assert type(context.store_name) is str


@pytest.mark.os_agnostic
def test_a_request_body_model_is_still_strict(generated: ModuleType) -> None:
    with pytest.raises(ValidationError, match=r"colour\n  Extra inputs are not permitted"):
        _models(generated).CreateOrderRequest(sku="s", colour="red")


@pytest.mark.os_agnostic
def test_a_model_requests_and_answers_share_still_decodes_an_answer_without_its_required_fields(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {"city": "Berlin"})])
    models = _models(generated)

    stored = _client(generated, transport).set_address(body=models.SetAddressRequest(address=models.Address(name="A", address_line1="Street 1")))

    assert (stored.name, stored.address_line1, stored.city) == (None, None, "Berlin")


@pytest.mark.os_agnostic
def test_a_shared_model_in_a_request_body_must_carry_its_required_fields(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {})])
    models = _models(generated)
    body = models.SetAddressRequest(address=models.Address(name="A", city="Berlin"))

    with pytest.raises(TypeError, match=r"^Address\.address_line1 is required in a request body$"):
        _client(generated, transport).set_address(body=body)

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_shared_model_in_a_list_body_is_checked_item_by_item(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204)])
    models = _models(generated)
    complete = models.Address(name="A", address_line1="Street 1")

    with pytest.raises(TypeError, match=r"^Address\.name is required in a request body$"):
        _client(generated, transport).replace_addresses(body=[complete, models.Address(address_line1="Street 2")])

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_model_requests_and_answers_share_decodes_an_answer_with_unknown_fields_and_enum_values(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {"city": "Berlin", "colour": "red", "kind": "SHED", "usedAs": ["HOME", "SHED"]})])
    models = _models(generated)

    stored = _client(generated, transport).set_address(body=models.SetAddressRequest(address=models.Address(name="A", address_line1="Street 1")))

    assert (stored.city, stored.kind, stored.used_as, stored.model_extra) == ("Berlin", "SHED", [models.AddressKind.HOME, "SHED"], {"colour": "red"})


@pytest.mark.os_agnostic
def test_a_shared_model_in_a_request_body_refuses_an_unknown_field(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {})])
    models = _models(generated)
    body = models.SetAddressRequest(address=models.Address(name="A", address_line1="Street 1", colour="red"))

    with pytest.raises(TypeError, match=r"^Address\.colour is an unknown field in a request body$"):
        _client(generated, transport).set_address(body=body)

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_shared_model_in_a_list_body_refuses_an_unknown_field_item_by_item(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204)])
    models = _models(generated)
    complete = models.Address(name="A", address_line1="Street 1")

    with pytest.raises(TypeError, match=r"^Address\.colour is an unknown field in a request body$"):
        _client(generated, transport).replace_addresses(body=[complete, models.Address(name="B", address_line1="Street 2", colour="red")])

    assert transport.requests == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("fields", "field"),
    [({"kind": "SHED"}, "kind"), ({"used_as": ["HOME", "SHED"]}, "used_as"), ({"kind_by_day": {"monday": "SHED"}}, "kind_by_day")],
    ids=["field", "list", "map"],
)
def test_a_shared_model_in_a_request_body_refuses_a_value_its_enum_does_not_hold(generated: ModuleType, fields: dict[str, object], field: str) -> None:
    transport = RecordingTransport([answer(200, {})])
    models = _models(generated)
    body = models.SetAddressRequest(address=models.Address(name="A", address_line1="Street 1", **fields))

    with pytest.raises(TypeError, match=rf"^Address\.{field}: 'SHED' is not a value of AddressKind in a request body$"):
        _client(generated, transport).set_address(body=body)

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_shared_model_in_a_list_body_refuses_an_unknown_enum_value_item_by_item(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(204)])
    models = _models(generated)
    complete = models.Address(name="A", address_line1="Street 1", kind="HOME")

    with pytest.raises(TypeError, match=r"^Address\.kind: 'SHED' is not a value of AddressKind in a request body$"):
        _client(generated, transport).replace_addresses(body=[complete, models.Address(name="B", address_line1="Street 2", kind="SHED")])

    assert transport.requests == []


@pytest.mark.os_agnostic
def test_a_shared_model_in_a_request_body_sends_known_enum_values_and_the_extra_fields_its_model_allows(generated: ModuleType) -> None:
    transport = RecordingTransport([answer(200, {})])
    models = _models(generated)
    address = models.Address(name="A", address_line1="Street 1", kind="HOME", used_as=[models.AddressKind.WORK], note=models.Note(text="t", colour="red"))

    _client(generated, transport).set_address(body=models.SetAddressRequest(address=address))

    (request,) = transport.requests
    assert request.body is not None
    assert json.loads(request.body) == {
        "address": {"name": "A", "addressLine1": "Street 1", "kind": "HOME", "usedAs": ["WORK"], "note": {"text": "t", "colour": "red"}},
    }


def _raises(generated: ModuleType, method: str) -> str:
    """Return the ``Raises:`` section of a generated method's docstring, on one line."""
    doc = getattr(generated.QuirksApiClient, method).__doc__ or ""
    return " ".join(doc.split("Raises:", 1)[1].split())


_PATH_VALUE = 'ParameterValueError: A value that cannot be sent (a ValueError): a path value that is empty, "." or "..".'
_BODY_TYPE_ERROR = (
    "TypeError: An unknown or a missing required keyword argument, or a request body in which a model answers carry too leaves out a field "
    "its model requires, carries a field its model does not declare, or holds a value its enum does not have."
)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("method", "present", "absent"),
    [
        ("set_address", [_BODY_TYPE_ERROR], ["ParameterValueError"]),
        ("get_blob", ["TypeError: An unknown or a missing required keyword argument.", _PATH_VALUE], ["request body"]),
        ("create_upload_destination", ['a path-valued parameter with an empty, "." or ".." segment.'], ["a path value that is empty"]),
        ("get_messaging_actions", ["TypeError: An unknown or a missing required keyword argument."], ["ParameterValueError", "request body"]),
        ("get_topics", ["AmazonApiError: The call was built and failed"], ["ParameterValueError"]),
    ],
    ids=["body", "path", "greedy-path", "no-parameters", "query-only"],
)
def test_a_method_docstring_names_exactly_what_it_raises(generated: ModuleType, method: str, present: list[str], absent: list[str]) -> None:
    section = _raises(generated, method)

    assert [text for text in present if text not in section] == []
    assert [text for text in absent if text in section] == []
    assert section.endswith("lib_amazon_api.domain.errors.AmazonApiError: The call was built and failed; the subclass says how.")


def _variant(path: list[str | int], value: object) -> dict[str, Any]:
    document = copy.deepcopy(FIXTURE)
    node: Any = document
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return document


_ORDER = ["definitions", "CreatedOrder", "properties"]
_TOPICS_OP = ["paths", f"{_ROOT}/topics", "get"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        ([*_ORDER, "email"], {"type": "string", "format": "email"}, "unhandled type 'string' with format 'email'"),
        (["definitions", "BusinessContext", "properties", "storeName"], {"type": "integer"}, "allOf parts define the property 'storeName' differently"),
        ([*_TOPICS_OP, "parameters", 0, "x-amazon-spds-greedy-path-parameter"], True, "a greedy parameter that is not a path parameter"),
        ([*_TOPICS_OP, "responses", "2XX"], {"description": "any"}, "unhandled status code '2XX'"),
        ([*_TOPICS_OP, "consumes"], ["application/hal+json"], "unhandled media type(s) in consumes"),
        ([*_TOPICS_OP, "produces"], ["application/xml"], "unhandled media type(s) in produces"),
    ],
)
def test_constructs_beyond_these_are_still_refused(tmp_path: Path, path: list[str | int], value: object, reason: str) -> None:
    spec_models = write_fixture(tmp_path, RELATIVE, _variant(path, value))

    with pytest.raises(UnhandledConstructError, match=re.escape(reason)):
        generate_file(spec_models, RELATIVE, commit="0" * 40)
