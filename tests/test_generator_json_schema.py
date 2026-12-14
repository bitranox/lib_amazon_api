"""The generator's JSON Schema (draft-07) dialect, one small fixture per construct of Amazon's schema files.

Each fixture is generated into a temporary module, imported, and exercised: parse-only models keep
what Amazon sends, request models refuse what a feed must not carry. Refusals are read from the
generator itself, on fixtures that hold one construct it does not handle.
"""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any

import pytest
from generate import UnhandledConstructError
from generate.naming import schema_module_name, schema_root_name
from generate.schemas_driver import SchemaSettings, build_schema_module
from generator_harness import imported_schema
from pydantic import TypeAdapter, ValidationError

from lib_amazon_api.apis._runtime import Limits, RequestModel, ResponseModel, check_limits
from lib_amazon_api.domain.errors import RequestLimitError

if TYPE_CHECKING:
    from pathlib import Path

_DRAFT = "http://json-schema.org/draft-07/schema#"
_PLACEHOLDER = "An explanation about the purpose of this instance."

RESPONSE: dict[str, Any] = {
    "$schema": _DRAFT,
    "$id": "http://example.com/example.json",
    "title": "The root schema",
    "description": "A notification.",
    "type": "object",
    "required": ["kind", "payload"],
    "properties": {
        "kind": {"type": "string", "enum": ["ONE", "TWO"], "default": "", "examples": ["ONE"]},
        "when": {"type": "string", "format": "date-time"},
        "day": {"type": "string", "format": "date"},
        "count": {"type": "integer", "format": "int32", "default": 0},
        "note": {"type": ["string", "null"], "description": "May be null."},
        "version": {"type": "string", "const": "2.0"},
        "tags": {"type": "array", "description": "Anything at all."},
        "payload": {
            "$id": "#/properties/payload",
            "title": "The Payload schema",
            "type": "object",
            "description": _PLACEHOLDER,
            "properties": {
                "offers": {"type": "array", "additionalItems": True, "items": [{"$ref": "#/definitions/Offer"}]},
                "prices": {
                    "type": "array",
                    "items": {
                        "$id": "#/properties/payload/properties/prices/items",
                        "anyOf": [
                            {
                                "$id": "#/a/0",
                                "title": "The first anyOf schema",
                                "type": "object",
                                "required": ["amount", "currency"],
                                "properties": {"amount": {"$id": "#/a/0/amount", "type": "number"}, "currency": {"type": "string"}},
                            },
                            {
                                "$id": "#/a/1",
                                "title": "The second anyOf schema",
                                "type": "object",
                                "required": ["amount", "currency", "points"],
                                "properties": {
                                    "amount": {"$id": "#/a/1/amount", "type": "number", "description": "Differs only in annotations."},
                                    "currency": {"type": "string"},
                                    "points": {"type": "integer"},
                                },
                            },
                        ],
                    },
                },
                "single": {"type": "array", "items": {"anyOf": [{"type": "object", "properties": {"rank": {"type": "integer"}}}]}},
                "messages": {
                    "type": "array",
                    "items": {"type": "object", "properties": {"locale": {"type": "string"}}},
                    "contains": {"type": "object", "properties": {"locale": {"const": "en-US"}}, "required": ["locale"]},
                },
            },
            "required": ["offers", "loose"],
        },
    },
    "definitions": {"Offer": {"type": "object", "properties": {"sellerId": {"type": "string"}}, "required": ["sellerId"]}},
}

REQUEST: dict[str, Any] = {
    "$schema": _DRAFT,
    "$comment": "A feed.",
    "title": "A feed message",
    "type": "object",
    "required": ["messageId", "operationType"],
    "properties": {
        "messageId": {"type": "integer", "minimum": 1},
        "operationType": {"type": "string", "enum": ["UPDATE", "DELETE"]},
        "requirements": {"type": "string", "enum": ["LISTING", "LISTING_OFFER_ONLY"], "default": "LISTING"},
        "attributes": {"type": "object", "additionalProperties": True, "minProperties": 1},
        "comment": {"type": ["null", "string"]},
        "header": {"type": "object", "properties": {"version": {"type": "string", "const": "2.0"}}, "required": ["version"]},
    },
    "oneOf": [
        {"$comment": "UPDATE needs attributes.", "properties": {"operationType": {"const": "UPDATE", "type": "string"}}, "required": ["attributes", "comment"]},
        {"$comment": "DELETE carries none.", "properties": {"operationType": {"const": "DELETE"}, "attributes": False, "requirements": False}},
    ],
}


def _refusal(tmp_path: Path, document: dict[str, Any], *, settings: SchemaSettings | None = None) -> str:
    """Generate ``document`` and return the reason the generator refuses it."""
    path = tmp_path / "schemas" / "feeds" / "fixture.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(UnhandledConstructError) as caught:
        build_schema_module(tmp_path / "schemas", "feeds/fixture.json", commit="0" * 40, settings=settings)
    return caught.value.reason


def _changed(document: dict[str, Any], path: list[str | int], value: object) -> dict[str, Any]:
    changed = copy.deepcopy(document)
    node: Any = changed
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return changed


_EXAMPLE: dict[str, Any] = {
    "kind": "THREE",
    "when": "Mon Oct 28 18:49:32 UTC 2019",
    "note": None,
    "version": "3.0",
    "tags": ["a", 1, {"b": None}],
    "unknownTop": 7,
    "payload": {
        "offers": [{"sellerId": "A"}, {"sellerId": "B", "extra": True}],
        "prices": [{"amount": 1.5, "currency": "EUR"}, {"amount": 2, "currency": "EUR", "points": 3}],
        "single": [{"rank": 1}],
        "messages": [{"locale": "de-DE"}],
    },
}


@pytest.mark.os_agnostic
def test_a_parse_only_document_keeps_what_amazon_sends_beyond_the_schema(tmp_path: Path) -> None:
    """An unknown enum value, a const that differs, a missing required field and an unknown field all parse (note 3.1)."""
    with imported_schema(tmp_path, RESPONSE) as module:
        parsed = module.Fixture.model_validate(_EXAMPLE)

    assert issubclass(module.Fixture, ResponseModel)
    assert parsed.kind == "THREE"
    assert parsed.version == "3.0"
    assert parsed.model_extra == {"unknownTop": 7}
    assert parsed.when.year == 2019
    assert parsed.payload.loose is None


@pytest.mark.os_agnostic
def test_a_type_array_with_null_reads_null_and_the_type(tmp_path: Path) -> None:
    """In a request model a required ``[T, "null"]`` field takes None, so the null comes from the type array."""
    with imported_schema(tmp_path / "request", REQUEST, request=True) as request:
        comment = request.FixtureUpdate.model_fields["comment"]
        assert (comment.annotation, comment.is_required()) == (str | None, True)
        assert request.FixtureUpdate(message_id=1, attributes={"a": 1}, comment=None).comment is None
        with pytest.raises(ValidationError, match="comment"):
            request.FixtureUpdate(message_id=1, attributes={"a": 1})
    with imported_schema(tmp_path, RESPONSE) as module:
        assert module.Fixture.model_validate({"note": None}).note is None
        assert module.Fixture.model_validate({"note": "text"}).note == "text"
        with pytest.raises(ValidationError):
            module.Fixture.model_validate({"note": ["not", "text"]})


@pytest.mark.os_agnostic
def test_a_one_entry_list_form_of_items_is_a_list_of_that_entry_for_every_element(tmp_path: Path) -> None:
    """Draft-07 checks only the first element; the generator reads every element as the entry's type (note 3.5)."""
    with imported_schema(tmp_path, RESPONSE) as module:
        offers = module.Fixture.model_validate(_EXAMPLE).payload.offers

    assert [type(offer).__name__ for offer in offers] == ["Offer", "Offer"]
    assert offers[1].seller_id == "B"


@pytest.mark.os_agnostic
def test_a_two_branch_any_of_merges_into_one_model_required_where_every_branch_requires(tmp_path: Path) -> None:
    with imported_schema(tmp_path, RESPONSE) as module:
        prices = module.Fixture.model_validate(_EXAMPLE).payload.prices
        merged = module.PayloadPrices

    assert [price.points for price in prices] == [None, 3]
    assert set(merged.model_fields) == {"amount", "currency", "points"}
    assert "Required in the schema; None when the document leaves it out." in (merged.model_fields["amount"].description or "")
    assert "Required in the schema" not in (merged.model_fields["points"].description or "")


@pytest.mark.os_agnostic
def test_a_one_branch_any_of_is_its_branch_and_contains_is_not_read(tmp_path: Path) -> None:
    with imported_schema(tmp_path, RESPONSE) as module:
        parsed = module.Fixture.model_validate(_EXAMPLE).payload

    assert parsed.single[0].rank == 1
    assert parsed.messages[0].locale == "de-DE"
    assert not hasattr(module, "PayloadMessagesContains")


@pytest.mark.os_agnostic
def test_titles_and_ids_name_nothing_and_placeholders_reach_no_docstring_or_default(tmp_path: Path) -> None:
    """Class names come from owner and property; title, $id, the placeholder description and default stay out (notes 3.2, 3.3)."""
    with imported_schema(tmp_path, RESPONSE) as module:
        names = set(module.__all__)
        empty = module.Fixture.model_validate({})

    assert {"Fixture", "Payload", "Kind", "Offer"} <= names
    assert not {name for name in names if "Schema" in name or "Root" in name or "Json" in name}
    assert module.Payload.__doc__ == "The Payload object."
    assert (empty.kind, empty.count) == (None, None)


@pytest.mark.os_agnostic
def test_draft_07_formats_read_as_dates_and_an_array_without_items_holds_any_value(tmp_path: Path) -> None:
    with imported_schema(tmp_path, RESPONSE) as module:
        parsed = module.Fixture.model_validate({"day": "2024-02-29", "count": 3, "tags": ["a", 1, None]})

    assert parsed.day.isoformat() == "2024-02-29"
    assert parsed.count == 3
    assert parsed.tags == ["a", 1, None]


@pytest.mark.os_agnostic
def test_a_required_name_without_a_property_is_a_field_of_any_value(tmp_path: Path) -> None:
    with imported_schema(tmp_path, RESPONSE) as module:
        parsed = module.Fixture.model_validate({"payload": {"loose": {"any": [1]}}})

    assert parsed.payload.loose == {"any": [1]}


@pytest.mark.os_agnostic
def test_a_one_of_with_const_is_a_union_of_request_models_discriminated_on_the_fixed_property(tmp_path: Path) -> None:
    with imported_schema(tmp_path, REQUEST, request=True) as module:
        adapter: TypeAdapter[Any] = TypeAdapter(module.Fixture)
        update = adapter.validate_python({"messageId": 1, "operationType": "UPDATE", "attributes": {"a": 1}, "comment": None, "header": {"version": "2.0"}})
        delete = adapter.validate_python({"messageId": 2, "operationType": "DELETE"})
        built = module.FixtureDelete(message_id=3)

    assert type(update).__name__ == "FixtureUpdate"
    assert type(delete).__name__ == "FixtureDelete"
    assert issubclass(type(update), RequestModel)
    assert built.model_dump(by_alias=True, exclude_none=True) == {"messageId": 3, "operationType": "DELETE"}
    assert update.header.model_dump(by_alias=True) == {"version": "2.0"}


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("message", "problem"),
    [
        ({"messageId": 2, "operationType": "DELETE", "attributes": {"a": 1}}, "extra_forbidden"),
        ({"messageId": 1, "operationType": "UPDATE"}, "missing"),
        ({"messageId": 1, "operationType": "UPDATE", "attributes": {}, "requirements": "OTHER"}, "enum"),
        ({"messageId": 1, "operationType": "PATCH"}, "union_tag_invalid"),
        ({"messageId": 1, "operationType": "UPDATE", "attributes": {}, "header": {"version": "3.0"}}, "literal_error"),
    ],
)
def test_a_feed_message_breaking_the_schema_is_refused(tmp_path: Path, message: dict[str, Any], problem: str) -> None:
    with imported_schema(tmp_path, REQUEST, request=True) as module:
        adapter: TypeAdapter[Any] = TypeAdapter(module.Fixture)
        with pytest.raises(ValidationError) as caught:
            adapter.validate_python(message)

    assert problem in {error["type"] for error in caught.value.errors()}


@pytest.mark.os_agnostic
def test_a_const_is_the_default_of_a_request_field_and_a_placeholder_default_is_not(tmp_path: Path) -> None:
    with imported_schema(tmp_path, REQUEST, request=True) as module:
        defaults = {name: field.default for name, field in module.FixtureHeader.model_fields.items()}
        assert defaults == {"version": "2.0"}
        header = module.FixtureHeader()
        update = module.FixtureUpdate(message_id=1, attributes={"a": 1}, comment=None)

    assert header.version == "2.0"
    assert update.operation_type == "UPDATE"
    assert update.requirements is None


@pytest.mark.os_agnostic
def test_min_properties_on_a_request_map_is_a_checked_limit(tmp_path: Path) -> None:
    with imported_schema(tmp_path, REQUEST, request=True) as module:
        limits = module.FixtureUpdate.limits_in_requests__["attributes"]

    assert limits == Limits(min_properties=1)
    with pytest.raises(RequestLimitError, match=r"'attributes' must hold at least 1 entry \(minProperties 1 in the model\)"):
        check_limits({}, limits=limits, operation="upload", field="'attributes'")


@pytest.mark.os_agnostic
def test_a_root_reference_makes_the_root_an_alias_named_after_the_file_or_its_document(tmp_path: Path) -> None:
    """A root $ref aliases its target; when a definition holds the file's name the root is <Name>Document (note 3.6)."""
    document = {
        "$schema": _DRAFT,
        "$ref": "#/definitions/Envelope",
        "type": "object",
        "description": "Ignored beside $ref.",
        "definitions": {
            "Envelope": {"type": "object", "properties": {"inner": {"$ref": "#/definitions/Fixture"}}},
            "Fixture": {"type": "object", "properties": {"value": {"type": "string"}}},
        },
    }
    with imported_schema(tmp_path, document) as module:
        assert module.FixtureDocument is module.Envelope
        assert module.FixtureDocument.model_validate({"inner": {"value": "x"}}).inner.value == "x"


@pytest.mark.os_agnostic
def test_a_hash_ref_typo_is_refused_unless_the_override_table_names_the_file_and_target(tmp_path: Path) -> None:
    document = {
        "$schema": _DRAFT,
        "#ref": "#/definitions/Envelope",
        "type": "object",
        "definitions": {"Envelope": {"type": "object", "properties": {"value": {"type": "string"}}}},
    }
    wrong = SchemaSettings(request_files=frozenset(), typo_refs={"feeds/fixture.json": "#/definitions/Other"})
    right = SchemaSettings(request_files=frozenset(), typo_refs={"feeds/fixture.json": "#/definitions/Envelope"})

    assert "is no keyword" in _refusal(tmp_path / "none", document)
    assert "is no keyword" in _refusal(tmp_path / "wrong", document, settings=wrong)
    with imported_schema(tmp_path / "right", document, settings=right) as module:
        assert module.Fixture is module.Envelope


@pytest.mark.os_agnostic
def test_the_root_name_in_inline_class_names_is_one_setting(tmp_path: Path) -> None:
    long = SchemaSettings(request_files=frozenset(), root_in_child_names=True)
    with imported_schema(tmp_path, RESPONSE, settings=long) as module:
        names = set(module.__all__)

    assert {"Fixture", "FixturePayload", "FixturePayloadPrices", "FixtureKind"} <= names
    assert "Payload" not in names


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        (["properties", "note", "type"], ["string", "integer"], "the type array"),
        (["properties", "note", "type"], ["null", "null"], "the type array"),
        (["properties", "payload", "properties", "offers", "items"], [{"type": "string"}, {"type": "integer"}], "a tuple of item schemas"),
        (["properties", "payload", "properties", "offers", "additionalItems"], False, "a tuple of item schemas"),
        (["properties", "count"], False, "expected an object"),
        (["properties", "version", "const"], 2, "only a string const"),
        (["properties", "when", "format"], "dateTime", "unhandled type 'string' with format 'dateTime'"),
        (["properties", "count", "format"], "int64", "unhandled type 'integer' with format 'int64'"),
        (["properties", "kind", "patternProperties"], {}, "unhandled keyword(s) patternProperties"),
        (["properties", "payload", "properties", "prices", "items", "anyOf", 1, "properties", "currency"], {"type": "integer"}, "differently"),
        (["properties", "payload", "properties", "single", "items", "type"], "object", "a one-branch anyOf beside other keywords"),
        (["$ref"], "#/definitions/Offer", None),
    ],
)
def test_an_unhandled_construct_is_refused_with_its_reason(tmp_path: Path, path: list[str | int], value: object, reason: str | None) -> None:
    if reason is None:
        # A root $ref beside properties: draft-07 ignores the properties; the root is the alias.
        with imported_schema(tmp_path, _changed(RESPONSE, path, value)) as module:
            assert module.Fixture is module.Offer
        return
    assert reason in _refusal(tmp_path, _changed(RESPONSE, path, value))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ((["oneOf", 1, "properties", "unknown"], False), "the shared properties do not declare"),
        ((["oneOf", 1, "properties", "operationType"], {"enum": ["DELETE"]}), "unhandled keyword(s) enum"),
        ((["oneOf", 1, "properties", "operationType"], False), "does not fix exactly one property"),
        ((["oneOf", 1, "properties", "operationType", "const"], "UPDATE"), "a value of their own"),
        ((["oneOf", 1, "title"], "x"), "unhandled keyword(s) title"),
        ((["oneOf", 1, "properties"], {"messageId": {"const": "x"}}), "one and the same property"),
        ((["oneOf"], [REQUEST["oneOf"][0]]), "one and the same property"),
    ],
)
def test_a_one_of_the_generator_cannot_read_as_a_discriminated_union_is_refused(tmp_path: Path, change: tuple[list[str | int], object], reason: str) -> None:
    assert reason in _refusal(tmp_path, _changed(REQUEST, *change), settings=SchemaSettings(request_files=frozenset({"feeds/fixture.json"})))


@pytest.mark.os_agnostic
def test_contains_in_a_document_the_caller_builds_is_refused(tmp_path: Path) -> None:
    document = _changed(REQUEST, ["properties", "tags"], {"type": "array", "items": {"type": "string"}, "contains": {"const": "x"}})

    assert "leaves keywords unread" in _refusal(tmp_path, document, settings=SchemaSettings(request_files=frozenset({"feeds/fixture.json"})))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("stem", "module", "root"),
    [
        ("ListingsItemIssuesChangeNotification_2023-12-13", "listings_item_issues_change_notification_2023_12_13", "ListingsItemIssuesChangeNotification"),
        ("ListingsItemIssuesChangeNotification", "listings_item_issues_change_notification", "ListingsItemIssuesChangeNotification"),
        ("accountHealthReport-2020-11-18", "account_health_report_2020_11_18", "AccountHealthReport"),
        ("listings-feed-schema-v2", "listings_feed_schema_v2", "ListingsFeed"),
        ("listings-feed-processing-report-schema-v2", "listings_feed_processing_report_schema_v2", "ListingsFeedProcessingReport"),
        ("B2bAnyOfferChangedNotification", "b2b_any_offer_changed_notification", "B2bAnyOfferChangedNotification"),
    ],
)
def test_a_versioned_file_keeps_its_version_in_the_module_and_drops_it_from_the_root_class(stem: str, module: str, root: str) -> None:
    assert (schema_module_name(stem), schema_root_name(stem)) == (module, root)
