"""Swagger 2.0 schemas to the generator's type expressions, models, enums and aliases.

One :class:`SchemaConverter` reads the ``definitions`` of one model file. Every schema keyword
is either handled, deliberately ignored, or refused. The validation keywords (item counts,
lengths, ranges, patterns) become :class:`~generate.ir.Limits` beside the type, never part of it:
a response model must not refuse what Amazon sends, and the generated client checks requests
against them before sending. :meth:`SchemaConverter.limits_of` adds the limits of a referenced
alias and of an array's items; a keyword written on a kind of value it does not apply to is left
out and listed in :attr:`SchemaConverter.ignored_limits`.

Constructs:

- ``$ref`` to ``#/definitions/...``; a definition becomes a model (it has ``properties`` or
  ``allOf``), an enum (it has ``enum``) or an alias (anything else, expanded where it is used).
- ``allOf`` is flattened into one model; the parts' properties and required lists are merged.
- An inline object with ``properties`` or an inline ``enum`` becomes a class named after its
  owner and property (``ItemRelationship`` + ``type`` -> ``ItemRelationshipType``).
- ``additionalProperties`` without ``properties`` is a map; beside ``properties`` it lets the
  model keep fields it does not declare.
- A definition that refers to itself (``ItemBrowseClassification.parent``) is a model that names
  itself; pydantic resolves the forward reference.
"""

from __future__ import annotations

import itertools
from dataclasses import replace

from .ir import AliasDecl, EnumDecl, EnumMember, FieldDecl, Limits, ListOf, MapOf, ModelDecl, Named, NamedKind, Prim, TypeExpr
from .jsonutil import JsonMap, UnhandledConstructError, as_map, check_keys, get_list, get_map, opt_map, opt_str
from .limits import read_limits, with_limits
from .naming import class_name, enum_member_name, pascal_case, safe_identifier, snake_case

__all__ = [
    "BOOL",
    "FLOAT",
    "INT",
    "JSON_VALUE",
    "SCHEMA_KEYS",
    "STR",
    "SchemaConverter",
]

#: Keywords a schema may carry. Validation keywords and examples are accepted and not enforced.
SCHEMA_KEYS = frozenset(
    {
        "$ref",
        "type",
        "format",
        "description",
        "title",
        "properties",
        "required",
        "items",
        "enum",
        "allOf",
        "additionalProperties",
        "x-docgen-enum-table-extension",
        "example",
        "x-example",
        "default",
        "readOnly",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minLength",
        "maxLength",
        "pattern",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
    }
)

STR = Prim("str")
INT = Prim("int")
FLOAT = Prim("float")
BOOL = Prim("bool")
JSON_VALUE = Prim("_JsonValue", frozenset({"json_value"}))
# An answer may write a date-time in Amazon's non-ISO form; a request always sends ISO 8601.
_DATETIME = Prim("_dt.datetime", frozenset({"datetime"}), response_text="_AmazonDatetime", response_needs=frozenset({"amazon_datetime"}))
_DATE = Prim("_dt.date", frozenset({"datetime"}))

# Formats with a Python type of their own, and formats that stay text. Any other format is
# refused, so a format that changes the meaning of a value is never read as a plain string.
# Four entries are Amazon's own spellings rather than Swagger formats, each read where it occurs:
# "dateTime" is date-time misspelt (shippingV2 DateRange, CollectionFormsHistoryRecord);
# "boolean" on a string query parameter means the text true/false (vendorOrders and both
# vendorDirectFulfillmentOrders files), so the method takes a bool and sends "true"/"false";
# "[A-Z]{2}" is a pattern written into format (fulfillmentInboundV0 ShipToCountryCode) and
# "application/pdf" a media type written into format (shippingV2 CollectionsFormDocument).
_STRING_FORMATS: dict[str | None, Prim] = {
    None: STR,
    "date-time": _DATETIME,
    "dateTime": _DATETIME,
    "date": _DATE,
    "byte": STR,
    "uri": STR,
    "ip": STR,
    "boolean": BOOL,
    "[A-Z]{2}": STR,
    "application/pdf": STR,
}
_INTEGER_FORMATS = frozenset({None, "int32", "int64"})
# A number with an integer format (externalFulfillmentShipments, replenishment, services): the
# type decides and the format is only a size hint, so the value stays a float and a fraction
# Amazon may send is not refused.
_NUMBER_FORMATS = frozenset({None, "double", "float", "int32", "int64"})
_DEFINITION_PREFIX = "#/definitions/"


class SchemaConverter:
    """Reads the definitions of one model file into models, enums and aliases.

    Attributes:
        models: Generated models by class name, in the order they were first reached.
        enums: Generated enums by class name.
        aliases: Alias definitions by name.
        ignored_limits: One line per limit keyword written on a kind of value it does not apply
            to (``maxLength`` on an array), each pointer once.
    """

    def __init__(self, document: JsonMap, *, where: str) -> None:
        """Prepare to read ``document``.

        Args:
            document: The parsed model file.
            where: The file's name, the prefix of every JSON pointer in a refusal.
        """
        self._where = where
        self._definitions: JsonMap = get_map(document, "definitions", where) if "definitions" in document else {}
        self._resolved: dict[str, TypeExpr] = {}
        self._alias_in_progress: set[str] = set()
        self._taken: dict[str, str] = {}
        self._inline_names: dict[str, str] = {}
        for name in self._definitions:
            self._class_name(name, f"{where}#/definitions/{name}")
        self.models: dict[str, ModelDecl] = {}
        self.enums: dict[str, EnumDecl] = {}
        self.aliases: dict[str, AliasDecl] = {}
        self._ignored: dict[str, None] = {}

    @property
    def ignored_limits(self) -> list[str]:
        """The ignored limit keywords, in the order they were met."""
        return list(self._ignored)

    def convert_definitions(self) -> None:
        """Read every definition, reachable or not."""
        for name in self._definitions:
            self.definition_type(name)

    def definition_type(self, name: str) -> TypeExpr:
        """Return the type a ``#/definitions/<name>`` reference stands for.

        Args:
            name: The definition name.

        Returns:
            A model or enum class, or the expanded type of an alias.

        Raises:
            UnhandledConstructError: The definition is missing, unhandled, or an alias refers to itself.
        """
        if name in self._resolved:
            return self._resolved[name]
        where = f"{self._where}#/definitions/{name}"
        if name not in self._definitions:
            raise UnhandledConstructError(where, "reference to a missing definition")
        schema = as_map(self._definitions[name], where)
        check_keys(schema, SCHEMA_KEYS, where)
        if "properties" in schema or "allOf" in schema:
            return self._model(self._class_name(name, where), schema, where, definition=name)
        if "enum" in schema:
            resolved = self._enum(self._class_name(name, where), schema, where)
            self._resolved[name] = resolved
            return resolved
        return self._alias(name, schema, where)

    def type_of(self, schema: JsonMap, *, owner: str, prop: str, where: str) -> TypeExpr:
        """Return the type of a property, parameter or response schema.

        Args:
            schema: The schema.
            owner: The class or operation the schema belongs to (names inline classes).
            prop: The property or parameter name (names inline classes).
            where: The schema's JSON pointer.

        Returns:
            The type expression.

        Raises:
            UnhandledConstructError: An unhandled keyword, type, format or reference.
        """
        check_keys(schema, SCHEMA_KEYS, where)
        ref = opt_str(schema, "$ref", where)
        if ref is not None:
            return self._reference(ref, where)
        if "allOf" in schema or "properties" in schema:
            return self._model(self._inline_name(owner, prop, where), schema, where, definition=None)
        if "enum" in schema:
            return self._enum(self._inline_name(owner, prop, where), schema, where)
        return self._plain(schema, owner=owner, prop=prop, where=where)

    def limits_of(self, schema: JsonMap, type_expr: TypeExpr, *, where: str) -> Limits | None:
        """Return the limits a schema states for a value of ``type_expr`` (the type :meth:`type_of` gave it).

        A reference to an alias or an enum brings the limits of its definition; one to a model
        brings none (a model's fields carry their own). An array adds its items' limits.

        Args:
            schema: The schema.
            type_expr: Its type.
            where: The schema's JSON pointer.

        Returns:
            The limits, or None when there are none.

        Raises:
            UnhandledConstructError: A limit keyword with a value of the wrong JSON type, or limits
                on the values of a map (the generated client could not check them).
        """
        ref = opt_str(schema, "$ref", where)
        if ref is not None:
            name = ref.removeprefix(_DEFINITION_PREFIX)
            target = as_map(self._definitions[name], ref)
            if "properties" in target or "allOf" in target:
                return None
            return self.limits_of(target, type_expr, where=f"{self._where}#/definitions/{name}")
        kind, what = _kind(type_expr)
        ignored: list[str] = []
        own = read_limits(schema, kind=kind, what=what, where=where, ignored=ignored)
        self._ignored.update(dict.fromkeys(ignored))
        if isinstance(type_expr, MapOf) and isinstance(schema.get("additionalProperties"), dict):
            value_where = f"{where}/additionalProperties"
            if self.limits_of(get_map(schema, "additionalProperties", where), type_expr.value, where=value_where) is not None:
                raise UnhandledConstructError(value_where, "limits on the values of a map")
        if not isinstance(type_expr, ListOf) or "items" not in schema:
            return own
        items = self.limits_of(get_map(schema, "items", where), type_expr.item, where=f"{where}/items")
        if items is None:
            return own
        return replace(own or Limits(), items=items)

    def description_of(self, schema: JsonMap) -> str:
        """Return a schema's description, or the description of the definition it refers to."""
        text = schema.get("description")
        if isinstance(text, str):
            return text
        ref = schema.get("$ref")
        if isinstance(ref, str) and ref.startswith(_DEFINITION_PREFIX):
            target = self._definitions.get(ref.removeprefix(_DEFINITION_PREFIX))
            if target is not None:
                return self.description_of(as_map(target, ref))
        return ""

    def _reference(self, ref: str, where: str) -> TypeExpr:
        if not ref.startswith(_DEFINITION_PREFIX):
            raise UnhandledConstructError(where, f"unhandled reference {ref!r}")
        return self.definition_type(ref.removeprefix(_DEFINITION_PREFIX))

    def _plain(self, schema: JsonMap, *, owner: str, prop: str, where: str) -> TypeExpr:
        kind = opt_str(schema, "type", where)
        fmt = opt_str(schema, "format", where)
        if kind == "array":
            return ListOf(self.type_of(get_map(schema, "items", where), owner=owner, prop=prop, where=f"{where}/items"))
        if kind == "object" or (kind is None and "additionalProperties" in schema):
            return self._map(schema, owner=owner, prop=prop, where=where)
        if kind is None:
            return JSON_VALUE
        return _scalar(kind, fmt, where)

    def _map(self, schema: JsonMap, *, owner: str, prop: str, where: str) -> TypeExpr:
        extra = schema.get("additionalProperties", True)
        if extra is True:
            return MapOf(JSON_VALUE)
        if extra is False:
            raise UnhandledConstructError(where, "an object with neither properties nor additionalProperties")
        value = as_map(extra, f"{where}/additionalProperties")
        return MapOf(self.type_of(value, owner=owner, prop=prop, where=f"{where}/additionalProperties"))

    def _alias(self, name: str, schema: JsonMap, where: str) -> TypeExpr:
        if name in self._alias_in_progress:
            raise UnhandledConstructError(where, "an alias that refers to itself")
        self._alias_in_progress.add(name)
        try:
            target = (
                self.type_of(schema, owner=name, prop="Item", where=where) if "$ref" in schema else self._plain(schema, owner=name, prop="Item", where=where)
            )
        finally:
            self._alias_in_progress.discard(name)
        self._resolved[name] = target
        alias_name = self._class_name(name, where)
        self.aliases[alias_name] = AliasDecl(name=alias_name, doc=self.description_of(schema), target=target)
        return target

    def _class_name(self, name: str, where: str) -> str:
        candidate = class_name(name)
        owner = self._taken.get(candidate)
        if owner is not None and owner != where:
            raise UnhandledConstructError(where, f"class name {candidate!r} is already taken by {owner}")
        self._taken[candidate] = where
        return candidate

    def _inline_name(self, owner: str, prop: str, where: str) -> str:
        """Name an inline class ``<Owner><Prop>``; a name already held gets ``Inline``, ``Inline2`` ...

        Every definition holds its own name from the start (``__init__`` reserves them), so an
        inline enum ``Transaction.status`` never takes ``TransactionStatus`` from the
        definition of that name, whichever of the two is read first: it becomes
        ``TransactionStatusInline``.
        """
        known = self._inline_names.get(where)
        if known is not None:
            return known
        base = pascal_case(owner) + (pascal_case(prop) if prop else "")
        suffixes = itertools.chain(("", "Inline"), (f"Inline{number}" for number in itertools.count(2)))
        candidate = next(name for name in (class_name(base + suffix) for suffix in suffixes) if self._taken.get(name, where) == where)
        self._taken[candidate] = where
        self._inline_names[where] = candidate
        return candidate

    def _model(self, name: str, schema: JsonMap, where: str, *, definition: str | None) -> Named:
        named = Named(name, NamedKind.MODEL)
        if definition is not None:
            self._resolved[definition] = named
        if name in self.models:
            return named
        # Registered before its fields are read, so a field naming the model itself resolves.
        self.models[name] = ModelDecl(name=name, doc="", fields=(), origin=where)
        properties, required, extra = self._collect(schema, where)
        fields = self._fields(name, properties, required, where)
        self.models[name] = ModelDecl(name=name, doc=self.description_of(schema), fields=fields, origin=where, extra_allowed=extra)
        return named

    def _collect(self, schema: JsonMap, where: str) -> tuple[dict[str, tuple[JsonMap, str]], set[str], bool]:
        """Return the properties (schema and pointer), required names and extra flag, allOf flattened."""
        properties: dict[str, tuple[JsonMap, str]] = {}
        required: set[str] = set()
        extra = "additionalProperties" in schema and schema["additionalProperties"] is not False
        for index, part in enumerate(get_list(schema, "allOf", where)):
            part_where = f"{where}/allOf/{index}"
            part_map = self._dereference(as_map(part, part_where), part_where)
            sub_props, sub_required, sub_extra = self._collect(part_map, part_where)
            _merge(properties, sub_props, part_where)
            required |= sub_required
            extra = extra or sub_extra
        own = opt_map(schema, "properties", where) or {}
        _merge(properties, {key: (as_map(value, f"{where}/properties/{key}"), f"{where}/properties/{key}") for key, value in own.items()}, where)
        required |= {str(item) for item in get_list(schema, "required", where)}
        return properties, required, extra

    def _dereference(self, part: JsonMap, where: str) -> JsonMap:
        ref = opt_str(part, "$ref", where)
        if ref is None:
            check_keys(part, SCHEMA_KEYS, where)
            return part
        if not ref.startswith(_DEFINITION_PREFIX) or ref.removeprefix(_DEFINITION_PREFIX) not in self._definitions:
            raise UnhandledConstructError(where, f"unhandled reference {ref!r}")
        return as_map(self._definitions[ref.removeprefix(_DEFINITION_PREFIX)], ref)

    def _fields(self, owner: str, properties: dict[str, tuple[JsonMap, str]], required: set[str], where: str) -> tuple[FieldDecl, ...]:
        unknown = sorted(required - set(properties))
        if unknown:
            raise UnhandledConstructError(where, f"required name(s) without a property: {', '.join(unknown)}")
        fields: list[FieldDecl] = []
        seen: dict[str, str] = {}
        for json_name, (schema, prop_where) in properties.items():
            py_name = safe_identifier(snake_case(json_name))
            if py_name in seen:
                raise UnhandledConstructError(prop_where, f"{json_name!r} and {seen[py_name]!r} both become the attribute {py_name!r}")
            seen[py_name] = json_name
            field_type = self.type_of(schema, owner=owner, prop=json_name, where=prop_where)
            limits = self.limits_of(schema, field_type, where=prop_where)
            doc = with_limits(self.description_of(schema), limits)
            fields.append(FieldDecl(py_name=py_name, json_name=json_name, type=field_type, required=json_name in required, doc=doc, limits=limits))
        return tuple(fields)

    def _enum(self, name: str, schema: JsonMap, where: str) -> Named:
        kind = opt_str(schema, "type", where)
        values = get_list(schema, "enum", where)
        if kind not in (None, "string") or not all(isinstance(value, str) for value in values):
            raise UnhandledConstructError(where, "an enum whose values are not all strings")
        docs = _enum_docs(schema, where)
        members: list[EnumMember] = []
        seen: set[str] = set()
        for value in (str(item) for item in values):
            member = enum_member_name(value)
            if member in seen:
                raise UnhandledConstructError(where, f"two enum values become the member {member!r}")
            seen.add(member)
            members.append(EnumMember(name=member, value=value, doc=docs.get(value, "")))
        self.enums[name] = EnumDecl(name=name, doc=self.description_of(schema), members=tuple(members), origin=where)
        return Named(name, NamedKind.ENUM)


def _is_plain_string(schema: JsonMap) -> bool:
    return schema.get("type") == "string" and not {"enum", "format", "$ref"} & set(schema)


def _is_string_enum(schema: JsonMap) -> bool:
    return schema.get("type") in (None, "string") and "enum" in schema and "$ref" not in schema


def _merge(target: dict[str, tuple[JsonMap, str]], extra: dict[str, tuple[JsonMap, str]], where: str) -> None:
    """Merge allOf properties; two parts may disagree only as a plain string against a string enum.

    finances_2024-06-19 ``Context`` joins the context kinds with allOf, and ``storeName`` is free
    text in ``AmazonPayContext`` but an enum in ``BusinessContext``. The merged property is the
    plain string, the wider of the two, so neither kind's values are refused. Any other
    disagreement is refused.
    """
    for key, value in extra.items():
        if key not in target or target[key][0] == value[0]:
            target.setdefault(key, value)
            continue
        current = target[key][0]
        if _is_plain_string(current) and _is_string_enum(value[0]):
            continue
        if _is_string_enum(current) and _is_plain_string(value[0]):
            target[key] = value
            continue
        raise UnhandledConstructError(where, f"allOf parts define the property {key!r} differently")


def _enum_docs(schema: JsonMap, where: str) -> dict[str, str]:
    docs: dict[str, str] = {}
    for index, entry in enumerate(get_list(schema, "x-docgen-enum-table-extension", where)):
        row = as_map(entry, f"{where}/x-docgen-enum-table-extension/{index}")
        value, text = row.get("value"), row.get("description")
        if isinstance(value, str) and isinstance(text, str):
            docs[value] = text
    return docs


def _kind(type_expr: TypeExpr) -> tuple[str | None, str]:
    """The kind of value a type holds, as the limit keywords name it (``array``, ``string``, ``number``), and in words."""
    if isinstance(type_expr, ListOf):
        return "array", "a list"
    if type_expr == STR or (isinstance(type_expr, Named) and type_expr.kind is NamedKind.ENUM):
        return "string", "a string"
    if type_expr in (INT, FLOAT):
        return "number", "a number"
    if isinstance(type_expr, Prim):
        return None, f"a {type_expr.text.removeprefix('_dt.').removeprefix('_')}"
    return None, "a model or a map"


def _scalar(kind: str, fmt: str | None, where: str) -> Prim:
    if kind == "string" and fmt in _STRING_FORMATS:
        return _STRING_FORMATS[fmt]
    if kind == "integer" and fmt in _INTEGER_FORMATS:
        return INT
    if kind == "number" and fmt in _NUMBER_FORMATS:
        return FLOAT
    if kind == "boolean" and fmt is None:
        return BOOL
    raise UnhandledConstructError(where, f"unhandled type {kind!r} with format {fmt!r}")
