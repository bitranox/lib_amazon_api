"""Swagger 2.0 schemas to the generator's type expressions, models, enums and aliases.

One :class:`SchemaConverter` reads the ``definitions`` of one model file. Every schema keyword
is either handled, deliberately ignored, or refused. The validation keywords (item counts,
lengths, ranges, patterns) become :class:`~generate.ir.Limits` beside the type, never part of it:
a response model must not refuse what Amazon sends, and the generated client checks requests
against them before sending. :meth:`SchemaConverter.limits_of` adds the limits of a referenced
alias and of an array's items; a keyword written on a kind of value it does not apply to is left
out and listed in :attr:`SchemaConverter.ignored_limits`, except ``minLength``/``maxLength`` on an
array, which count its items and are listed in :attr:`SchemaConverter.counted_limits`.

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

The same converter reads JSON Schema draft-07 documents (``spec/schemas``) in the
:attr:`Dialect.JSON_SCHEMA` dialect, which adds these rules and keeps every other one:

- Annotations (``$schema``, ``$id``, ``$comment``, ``title``, ``examples``, ``default``) never
  name or type anything; ``default`` never becomes a Python default (Amazon's generated
  notification schemas carry placeholder defaults such as ``""`` and ``0``), and the placeholder
  description those schemas carry (:data:`PLACEHOLDER_DESCRIPTION`) is dropped.
- Formats: ``date-time`` and ``date`` on a string, ``int32`` on an integer; nothing else.
- A type array ``[T, "null"]`` is ``T | None``; any other type array is refused.
- An array without ``items`` is a list of any JSON value, as draft-07 reads it.
- A required name without a property is a field of any JSON value (draft-07 requires the key and
  lets its value be anything); Swagger refuses it.
- A one-entry list form of ``items`` (with ``additionalItems`` true or absent) is a list of that
  entry's type, as the descriptions say, although draft-07 checks only the first element; a
  longer list form is refused. ``additionalItems`` beside an object ``items`` has no effect.
- ``const`` (a string) is a literal type.
- ``anyOf`` with one branch is that branch; with several object branches it is one model holding
  the union of their properties, required where every branch requires them. Two branches that
  define one property differently (beyond annotations) are refused.
- ``oneOf`` beside ``properties``, each branch fixing one shared property with ``const`` and
  ruling others out with ``false``: one model per branch, named after the const, and a union of
  them discriminated on that property. A ``false`` subschema anywhere else is refused.
- ``contains`` is not read: it constrains answers, which are never checked; each is listed in
  :attr:`SchemaConverter.ignored_keywords`.
- ``minProperties`` on a map is a limit (:attr:`~generate.ir.Limits.min_properties`).
- :meth:`SchemaConverter.convert_root` reads the document root: an object, a ``oneOf``, or a
  ``$ref`` (whose sibling keywords draft-07 ignores), which makes the root an alias of its target.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from enum import StrEnum

from .ir import NONE, AliasDecl, EnumDecl, EnumMember, FieldDecl, Limits, ListOf, LiteralOf, MapOf, ModelDecl, Named, NamedKind, Prim, TypeExpr, UnionOf
from .jsonutil import JsonMap, UnhandledConstructError, as_list, as_map, check_keys, get_list, get_map, opt_map, opt_str
from .limits import LimitNotes, read_limits, with_limits
from .naming import class_name, enum_member_name, pascal_case, safe_identifier, snake_case

__all__ = [
    "BOOL",
    "DECIMAL",
    "FLOAT",
    "INT",
    "JSON_SCHEMA_KEYS",
    "JSON_VALUE",
    "PLACEHOLDER_DESCRIPTION",
    "SCHEMA_KEYS",
    "STR",
    "Dialect",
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

#: Keywords a JSON Schema draft-07 schema may carry: the Swagger set plus the annotations and the
#: structure keywords the dialect reads (see the module docstring).
JSON_SCHEMA_KEYS = SCHEMA_KEYS | frozenset(
    {"$schema", "$id", "$comment", "examples", "const", "oneOf", "anyOf", "additionalItems", "contains", "minProperties"}
)

#: The description an online schema generator writes on every node it was given no text for
#: (239 times in seven notification schemas); it says nothing, so no docstring carries it.
PLACEHOLDER_DESCRIPTION = "An explanation about the purpose of this instance."

# Keywords that only annotate a schema: two anyOf branches that differ in these alone are equal.
_ANNOTATIONS = frozenset({"$id", "$comment", "title", "description", "examples", "example", "default"})
# Keywords whose value is a schema, a list of schemas, or a map of schemas (the positions _shape walks).
_SUBSCHEMA = frozenset({"items", "additionalProperties", "additionalItems", "contains"})
_SUBSCHEMA_LISTS = frozenset({"allOf", "anyOf", "oneOf"})
_SUBSCHEMA_MAPS = frozenset({"properties", "definitions"})
# The keywords a oneOf branch may carry, and a property a branch fixes with const.
_UNDECLARED = "The schema requires this name but declares no property for it, so its value may be anything."
_BRANCH_KEYS = frozenset({"$comment", "properties", "required"})
_CONST_KEYS = frozenset({"const", "type"})


class Dialect(StrEnum):
    """Which schema language a file is written in."""

    SWAGGER = "swagger"
    JSON_SCHEMA = "json-schema"


STR = Prim("str")
INT = Prim("int")
FLOAT = Prim("float")
DECIMAL = Prim("_AmazonDecimal", frozenset({"amazon_decimal"}))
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
# Amazon names its decimal type in the definitions, not in a format: a number definition called
# BigDecimal (finances, transfers, seller wallet), BigDecimalType (fulfillmentInboundV0) or
# Decimal (externalFulfillmentShipments) is a money amount or a rate, read and written as a
# Decimal so no digit is rounded; every other number stays a float.
_DECIMAL_DEFINITIONS = frozenset({"BigDecimal", "BigDecimalType", "Decimal"})


@dataclass(frozen=True, slots=True)
class _Formats:
    """The formats a dialect knows for each scalar type (None: no format)."""

    strings: dict[str | None, Prim]
    integers: frozenset[str | None]
    numbers: frozenset[str | None]


_SWAGGER_FORMATS = _Formats(_STRING_FORMATS, _INTEGER_FORMATS, _NUMBER_FORMATS)
# Every format the JSON Schema documents use: Amazon's Swagger misspellings stay Swagger-only.
_JSON_SCHEMA_FORMATS = _Formats({None: STR, "date-time": _DATETIME, "date": _DATE}, frozenset({None, "int32"}), frozenset({None}))


class SchemaConverter:
    """Reads the definitions of one model file into models, enums and aliases.

    Attributes:
        models: Generated models by class name, in the order they were first reached.
        enums: Generated enums by class name.
        aliases: Alias definitions by name.
        ignored_limits: One line per limit keyword written on a kind of value it does not apply
            to (``pattern`` on a number), each pointer once.
        counted_limits: One line per ``minLength``/``maxLength`` on an array, read as an item
            count, each pointer once.
        tuple_items: The arrays whose ``items`` is a one-entry list, read as a list of that entry
            (JSON Schema only).
        untyped_items: The arrays without ``items``, read as a list of any JSON value (JSON Schema only).
        undeclared_required: Required names the schema declares no property for, each a field of
            any JSON value (JSON Schema only).
        merged_any_of: The ``anyOf`` of several branches merged into one model (JSON Schema only).
        ignored_keywords: Keywords left unread, one line each (``contains``; JSON Schema only).
        unions: The ``oneOf`` read as a discriminated union of models (JSON Schema only).
        root: The name of the document root's class or alias, once :meth:`convert_root` ran.
    """

    def __init__(self, document: JsonMap, *, where: str, dialect: Dialect = Dialect.SWAGGER) -> None:
        """Prepare to read ``document``.

        Args:
            document: The parsed model file.
            where: The file's name, the prefix of every JSON pointer in a refusal.
            dialect: The schema language the file is written in.
        """
        self._where = where
        self._json = dialect is Dialect.JSON_SCHEMA
        self._keys = JSON_SCHEMA_KEYS if self._json else SCHEMA_KEYS
        self._formats = _JSON_SCHEMA_FORMATS if self._json else _SWAGGER_FORMATS
        self.tuple_items: list[str] = []
        self.untyped_items: list[str] = []
        self.undeclared_required: list[str] = []
        self.merged_any_of: list[str] = []
        self.ignored_keywords: list[str] = []
        self.unions: list[str] = []
        self.root: str | None = None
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
        self._counted: dict[str, None] = {}

    @property
    def ignored_limits(self) -> list[str]:
        """The ignored limit keywords, in the order they were met."""
        return list(self._ignored)

    @property
    def counted_limits(self) -> list[str]:
        """The lengths on arrays read as item counts, in the order they were met."""
        return list(self._counted)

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
        check_keys(schema, self._keys, where)
        if {"oneOf", "anyOf", "const"} & set(schema):
            raise UnhandledConstructError(where, "oneOf, anyOf or const in a definition")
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
        check_keys(schema, self._keys, where)
        ref = opt_str(schema, "$ref", where)
        if ref is not None:
            return self._reference(ref, where)
        special = self._json_schema_type(schema, owner=owner, prop=prop, where=where) if self._json else None
        if special is not None:
            return special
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
        notes = LimitNotes()
        own = read_limits(schema, kind=kind, what=what, where=where, notes=notes)
        self._ignored.update(dict.fromkeys(notes.ignored))
        self._counted.update(dict.fromkeys(notes.counted))
        if isinstance(type_expr, MapOf) and isinstance(schema.get("additionalProperties"), dict):
            value_where = f"{where}/additionalProperties"
            if self.limits_of(get_map(schema, "additionalProperties", where), type_expr.value, where=value_where) is not None:
                raise UnhandledConstructError(value_where, "limits on the values of a map")
        if not isinstance(type_expr, ListOf) or "items" not in schema:
            return own
        items_schema, items_where = _items(schema, where)
        items = self.limits_of(items_schema, type_expr.item, where=items_where)
        if items is None:
            return own
        return replace(own or Limits(), items=items)

    def description_of(self, schema: JsonMap) -> str:
        """Return a schema's description, or the description of the definition it refers to."""
        text = schema.get("description")
        if isinstance(text, str):
            return "" if self._json and text.strip() == PLACEHOLDER_DESCRIPTION else text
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

    def convert_root(self, document: JsonMap, *, name: str, typo_ref: str | None = None, root_in_child_names: bool = True) -> str:
        """Read a JSON Schema document's root and return the name of its class or alias.

        The root is named ``name``, or ``<name>Document`` when a definition already holds that
        name. An object root is a model, a ``oneOf`` root an alias of the union, and a ``$ref``
        root an alias of its target (draft-07 ignores the keywords beside ``$ref``).

        Args:
            document: The parsed schema file.
            name: The root's name, derived from the file name.
            typo_ref: The target of a ``#ref`` the override table accepts at this root as the
                ``$ref`` it was meant to be; None refuses any ``#ref``.
            root_in_child_names: Name the inline classes of an object root's properties after the
                root and the property (``<Root>Payload``), as every other inline class is named
                after its owner; False names them after the property alone (``Payload``), which
                the module already scopes.

        Returns:
            The class or alias name.

        Raises:
            UnhandledConstructError: A ``#ref`` the table does not name, or a root of another shape.
        """
        where = f"{self._where}#"
        body = {key: value for key, value in document.items() if key != "definitions"}
        typo = body.pop("#ref", None)
        if typo is not None:
            if typo != typo_ref:
                raise UnhandledConstructError(where, f"'#ref' {typo!r} is no keyword (a typo for '$ref'?) and the override table does not name it")
            body["$ref"] = typo
        check_keys(body, self._keys, where)
        root = name if name not in self._taken else f"{name}Document"
        ref = opt_str(body, "$ref", where)
        if ref is not None:
            target: TypeExpr = self._reference(ref, where)
        elif "oneOf" in body:
            target = self._one_of(body, owner=root, prop="", where=where)
        elif "properties" in body:
            child_owner = None if root_in_child_names else ""
            target = self._model(self._class_name(root, where), body, where, definition=None, child_owner=child_owner)
            self.root = root
            return root
        else:
            raise UnhandledConstructError(where, "a root that is neither an object, a oneOf nor a reference")
        self.aliases[self._class_name(root, where)] = AliasDecl(name=root, doc=self.description_of(body), target=target)
        self.root = root
        return root

    def _json_schema_type(self, schema: JsonMap, *, owner: str, prop: str, where: str) -> TypeExpr | None:
        """The type of a schema whose JSON Schema keywords decide it, or None to read it as Swagger does."""
        if "contains" in schema:
            self.ignored_keywords.append(f"{where}/contains: not read (answers are not checked)")
        if "const" in schema:
            return _const(schema, where)
        if "oneOf" in schema:
            return self._one_of(schema, owner=owner, prop=prop, where=where)
        branches = get_list(schema, "anyOf", where)
        if len(branches) == 1:
            if set(schema) - _ANNOTATIONS - {"anyOf"}:
                raise UnhandledConstructError(where, "a one-branch anyOf beside other keywords")
            return self.type_of(as_map(branches[0], f"{where}/anyOf/0"), owner=owner, prop=prop, where=f"{where}/anyOf/0")
        if branches:
            return self._model(self._inline_name(owner, prop, where), schema, where, definition=None)
        return None

    def _plain(self, schema: JsonMap, *, owner: str, prop: str, where: str) -> TypeExpr:
        if self._json and isinstance(schema.get("type"), list):
            return self._nullable(schema, owner=owner, prop=prop, where=where)
        kind = opt_str(schema, "type", where)
        fmt = opt_str(schema, "format", where)
        if kind == "array" and self._json and "items" not in schema:
            # Draft-07 lets an array without ``items`` hold anything.
            self.untyped_items.append(where)
            return ListOf(JSON_VALUE)
        if kind == "array":
            items, items_where = _items(schema, where) if self._json else (get_map(schema, "items", where), f"{where}/items")
            if items_where.endswith("/items/0"):
                self.tuple_items.append(f"{where}/items")
            return ListOf(self.type_of(items, owner=owner, prop=prop, where=items_where))
        if kind == "object" or (kind is None and "additionalProperties" in schema):
            return self._map(schema, owner=owner, prop=prop, where=where)
        if kind is None:
            return JSON_VALUE
        return _scalar(kind, fmt, where, self._formats)

    def _nullable(self, schema: JsonMap, *, owner: str, prop: str, where: str) -> TypeExpr:
        """A type array: ``[T, "null"]`` (either order) is ``T | None``; any other is refused."""
        kinds = as_list(schema["type"], f"{where}/type")
        others = [kind for kind in kinds if kind != "null"]
        if kinds.count("null") != 1 or len(others) != 1 or not isinstance(others[0], str):
            raise UnhandledConstructError(f"{where}/type", f"the type array {kinds!r} (only [T, 'null'] is read)")
        inner = self.type_of({**schema, "type": others[0]}, owner=owner, prop=prop, where=where)
        return UnionOf((inner, NONE))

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
        if target == FLOAT and name in _DECIMAL_DEFINITIONS and not self._json:
            target = DECIMAL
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
        base = (pascal_case(owner) if owner else "") + (pascal_case(prop) if prop else "")
        suffixes = itertools.chain(("", "Inline"), (f"Inline{number}" for number in itertools.count(2)))
        candidate = next(name for name in (class_name(base + suffix) for suffix in suffixes) if self._taken.get(name, where) == where)
        self._taken[candidate] = where
        self._inline_names[where] = candidate
        return candidate

    def _model(self, name: str, schema: JsonMap, where: str, *, definition: str | None, child_owner: str | None = None) -> Named:
        """Read an object schema into the model ``name``; its inline classes are named after ``child_owner`` (``name`` when None)."""
        named = Named(name, NamedKind.MODEL)
        if definition is not None:
            self._resolved[definition] = named
        if name in self.models:
            return named
        # Registered before its fields are read, so a field naming the model itself resolves.
        self.models[name] = ModelDecl(name=name, doc="", fields=(), origin=where)
        properties, required, extra = self._collect(schema, where)
        fields = self._fields(name if child_owner is None else child_owner, properties, required, where)
        self.models[name] = ModelDecl(name=name, doc=self.description_of(schema), fields=fields, origin=where, extra_allowed=extra)
        return named

    def _one_of(self, schema: JsonMap, *, owner: str, prop: str, where: str) -> UnionOf:
        """A ``oneOf`` of branches that each fix one shared property with ``const``: a model per branch, discriminated on it.

        Each branch model holds the shared properties minus those the branch sets to ``false``,
        the fixed property as its literal, and the shared required names plus the branch's.
        """
        if "properties" not in schema:
            raise UnhandledConstructError(where, "a oneOf without shared properties")
        shared, required, extra = self._collect(schema, where)
        base = (pascal_case(owner) if owner else "") + (pascal_case(prop) if prop else "")
        members: list[TypeExpr] = []
        tags: dict[str, str] = {}
        for index, branch in enumerate(get_list(schema, "oneOf", where)):
            branch_where = f"{where}/oneOf/{index}"
            branch_map = as_map(branch, branch_where)
            check_keys(branch_map, _BRANCH_KEYS, branch_where)
            properties, tag, value = _branch_properties(shared, opt_map(branch_map, "properties", branch_where) or {}, branch_where)
            if value in tags:
                raise UnhandledConstructError(branch_where, f"oneOf branches that do not each fix one property to a value of their own ({value!r} twice)")
            tags[value] = tag
            name = self._class_name(base + pascal_case(snake_case(value)), branch_where)
            comment = opt_str(branch_map, "$comment", branch_where) or ""
            doc = f"The variant whose ``{tag}`` is ``{value}``.\n\n{comment}".strip()
            branch_required = required | {str(item) for item in get_list(branch_map, "required", branch_where)}
            self.models[name] = ModelDecl(name=name, doc="", fields=(), origin=branch_where)
            # Named after the union, not the branch: every branch shares these properties' classes.
            fields = self._fields(base, properties, branch_required, branch_where)
            self.models[name] = ModelDecl(name=name, doc=doc, fields=fields, origin=branch_where, extra_allowed=extra)
            members.append(Named(name, NamedKind.MODEL))
        if len(set(tags.values())) != 1 or not members[1:]:
            raise UnhandledConstructError(where, "oneOf branches that do not each fix one and the same property")
        self.unions.append(where)
        return UnionOf(tuple(members), discriminator=safe_identifier(snake_case(next(iter(tags.values())))))

    def _collect(self, schema: JsonMap, where: str) -> tuple[dict[str, tuple[JsonMap, str]], set[str], bool]:
        """Return the properties (schema and pointer), required names and extra flag, allOf flattened, anyOf merged."""
        properties: dict[str, tuple[JsonMap, str]] = {}
        required: set[str] = set()
        extra = "additionalProperties" in schema and schema["additionalProperties"] is not False
        if self._json and "anyOf" in schema:
            branch_properties, required, extra = self._merge_any_of(schema, where, extra=extra)
            _merge(properties, branch_properties, where)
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

    def _merge_any_of(self, schema: JsonMap, where: str, *, extra: bool) -> tuple[dict[str, tuple[JsonMap, str]], set[str], bool]:
        """Merge the object branches of an ``anyOf``: every property, required where all branches require it."""
        properties: dict[str, tuple[JsonMap, str]] = {}
        required: set[str] | None = None
        for index, branch in enumerate(get_list(schema, "anyOf", where)):
            branch_where = f"{where}/anyOf/{index}"
            branch_map = as_map(branch, branch_where)
            check_keys(branch_map, self._keys, branch_where)
            if "properties" not in branch_map or {"$ref", "anyOf", "oneOf"} & set(branch_map):
                raise UnhandledConstructError(branch_where, "an anyOf branch that is not an object with properties")
            branch_properties, branch_required, branch_extra = self._collect(branch_map, branch_where)
            for key, value in branch_properties.items():
                if key in properties and _shape(properties[key][0]) != _shape(value[0]):
                    raise UnhandledConstructError(branch_where, f"anyOf branches define the property {key!r} differently")
                properties.setdefault(key, value)
            required = branch_required if required is None else required & branch_required
            extra = extra or branch_extra
        self.merged_any_of.append(where)
        return properties, required or set(), extra

    def _dereference(self, part: JsonMap, where: str) -> JsonMap:
        ref = opt_str(part, "$ref", where)
        if ref is None:
            check_keys(part, self._keys, where)
            return part
        if not ref.startswith(_DEFINITION_PREFIX) or ref.removeprefix(_DEFINITION_PREFIX) not in self._definitions:
            raise UnhandledConstructError(where, f"unhandled reference {ref!r}")
        return as_map(self._definitions[ref.removeprefix(_DEFINITION_PREFIX)], ref)

    def _fields(self, owner: str, properties: dict[str, tuple[JsonMap, str]], required: set[str], where: str) -> tuple[FieldDecl, ...]:
        unknown = sorted(required - set(properties))
        if unknown and not self._json:
            raise UnhandledConstructError(where, f"required name(s) without a property: {', '.join(unknown)}")
        for name in unknown:
            # Draft-07 requires the key and lets its value be anything.
            self.undeclared_required.append(f"{where}: {name}")
            properties = {**properties, name: ({"description": _UNDECLARED}, f"{where}/required/{name}")}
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
            default = field_type.value if isinstance(field_type, LiteralOf) else None
            fields.append(
                FieldDecl(py_name=py_name, json_name=json_name, type=field_type, required=json_name in required, doc=doc, limits=limits, default=default)
            )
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
    """The kind of value a type holds, as the limit keywords name it (``array``, ``string``, ``number``, ``object``), and in words."""
    if isinstance(type_expr, UnionOf):
        others = [member for member in type_expr.members if member != NONE]
        return _kind(others[0]) if len(others) == 1 else ("object", "a model or a map")
    if isinstance(type_expr, ListOf):
        return "array", "a list"
    if type_expr == STR or isinstance(type_expr, LiteralOf) or (isinstance(type_expr, Named) and type_expr.kind is NamedKind.ENUM):
        return "string", "a string"
    if type_expr in (INT, FLOAT, DECIMAL):
        return "number", "a number"
    if isinstance(type_expr, Prim):
        return None, f"a {type_expr.text.removeprefix('_dt.').removeprefix('_')}"
    return "object", "a model or a map"


def _items(schema: JsonMap, where: str) -> tuple[JsonMap, str]:
    """The item schema of an array and its pointer; a one-entry list form (JSON Schema) is that entry.

    Draft-07 reads a list form as a tuple: it checks the first element against the entry and lets
    any further ones pass (``additionalItems`` true or absent). Amazon's descriptions call such an
    array a list of offers or prices, so it is read as a list of the entry; a longer list form, or
    one that refuses further elements, is refused.
    """
    if not isinstance(schema.get("items"), list):
        return get_map(schema, "items", where), f"{where}/items"
    entries = as_list(schema["items"], f"{where}/items")
    if len(entries) != 1 or schema.get("additionalItems", True) is not True:
        raise UnhandledConstructError(f"{where}/items", "a tuple of item schemas (only a one-entry list open to further items is read)")
    return as_map(entries[0], f"{where}/items/0"), f"{where}/items/0"


def _const(schema: JsonMap, where: str) -> LiteralOf:
    value = schema["const"]
    if not isinstance(value, str) or schema.get("type", "string") != "string" or "enum" in schema:
        raise UnhandledConstructError(f"{where}/const", f"the const {value!r} (only a string const is read)")
    return LiteralOf(value)


def _branch_properties(shared: dict[str, tuple[JsonMap, str]], own: JsonMap, where: str) -> tuple[dict[str, tuple[JsonMap, str]], str, str]:
    """The properties of one oneOf branch, the property it fixes and the value it fixes it to.

    A branch may only rule a shared property out (``false``) or fix one with ``const``.
    """
    properties = dict(shared)
    fixed: list[tuple[str, str]] = []
    for key, value in own.items():
        key_where = f"{where}/properties/{key}"
        if key not in shared:
            raise UnhandledConstructError(key_where, "a oneOf branch property the shared properties do not declare")
        if value is False:
            del properties[key]
            continue
        value_map = as_map(value, key_where)
        check_keys(value_map, _CONST_KEYS, key_where)
        fixed.append((key, _const(value_map, key_where).value))
        properties[key] = (value_map, key_where)
    if len(fixed) != 1:
        raise UnhandledConstructError(where, "a oneOf branch that does not fix exactly one property with const")
    return properties, *fixed[0]


def _is_list(value: object) -> bool:
    """Whether ``value`` is a list; a plain bool, so the caller's ``value`` keeps its declared type."""
    return isinstance(value, list)


def _shape(schema: object) -> object:
    """A schema without its annotations, at schema positions only (a property named ``title`` stays)."""
    try:
        node = as_map(schema, "#")
    except UnhandledConstructError:
        return schema
    shaped: dict[str, object] = {}
    for key, value in node.items():
        if key in _ANNOTATIONS:
            continue
        if key in _SUBSCHEMA_LISTS or (key in _SUBSCHEMA and _is_list(value)):
            shaped[key] = [_shape(item) for item in as_list(value, key)]
        elif key in _SUBSCHEMA:
            shaped[key] = _shape(value)
        elif key in _SUBSCHEMA_MAPS:
            shaped[key] = {name: _shape(item) for name, item in as_map(value, key).items()}
        else:
            shaped[key] = value
    return shaped


def _scalar(kind: str, fmt: str | None, where: str, formats: _Formats) -> Prim:
    if kind == "string" and fmt in formats.strings:
        return formats.strings[fmt]
    if kind == "integer" and fmt in formats.integers:
        return INT
    if kind == "number" and fmt in formats.numbers:
        return FLOAT
    if kind == "boolean" and fmt is None:
        return BOOL
    raise UnhandledConstructError(where, f"unhandled type {kind!r} with format {fmt!r}")
