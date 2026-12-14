"""Render a file's models, enums and aliases as a ``models.py`` module.

The module does not use ``from __future__ import annotations``: pydantic evaluates the field
annotations, so every name they use is a real runtime import (which keeps the type-checking
import rules of the linter satisfied). Models are written in dependency order; a field that
names a model not yet defined (a self-reference, a cycle) gets a quoted annotation, which
pydantic resolves once the module is complete.

Direction decides the base class and how strict the fields are. A model any answer can carry is
a ``ResponseModel``: unknown fields are kept, enum fields stay open to values added later,
date-time fields also read Amazon's ``Mon Oct 28 18:49:32 UTC 2019`` form (``AmazonDatetime``), and
every field is optional (None when the answer leaves it out), because Amazon's answers do not
always carry the fields the model marks required; the field's docstring still says when the
model requires it. A model only requests carry is a ``RequestModel``: unknown fields are refused,
enum fields are strict, and a required field must be given. A model requests and answers share is
held to those three rules in a request body: the class names its required fields in
``required_in_requests__``, its enum fields with their enums in ``enums_in_requests__``, and sets
``extra_in_requests__`` when its model allows undeclared fields, and the request builder refuses a
body that breaks one of them.

Every model a request can carry, request-only or shared, names the limits its fields declare (item
counts, lengths, ranges, patterns) in ``limits_in_requests__``; the request builder checks a body
against them before sending. A model only answers carry gets no such table: answers are never
checked against limits.

The JSON Schema documents (``spec/schemas``) use the same two bases without the request-body
tables of a shared model: a document is either only parsed (``request_rules`` off) or only built.
A ``const`` is a ``Literal`` in a request model, given as the default since it allows no other
value, and plain text in an answer; a ``oneOf`` of models is an ``Annotated`` union with its
discriminator.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .ir import NONE, AliasDecl, EnumDecl, FieldDecl, ListOf, LiteralOf, MapOf, ModelDecl, Named, NamedKind, Prim, TypeExpr, UnionOf
from .limits import render_limits
from .text import LINE_LENGTH, append_docstring, docstring_lines

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = [
    "DOCUMENT_REQUIRED_NOTE",
    "REQUIRED_NOTE",
    "ModelsModule",
    "enum_ref",
    "model_refs",
    "named_leaves",
    "render_models",
    "render_type",
]

_LINE = LINE_LENGTH
# The name pattern bandit B105 and ruff S105 (its flake8-bandit port) match as a hardcoded password.
_SECRET_LIKE = re.compile(r"(^|_)(pas+wo?r?d|pass(phrase)?|pwd|token|secrete?)($|_)", re.IGNORECASE)
#: Ends the docstring of a field a response model makes optional although the model requires it.
REQUIRED_NOTE = "Required in the model; None when an answer leaves it out."
#: The same note for a parsed document (a report, a notification), whose schema requires the field.
DOCUMENT_REQUIRED_NOTE = "Required in the schema; None when the document leaves it out."
_IMPORT_LINES = {
    "datetime": "import datetime as _dt",
    "enum": "from enum import StrEnum as _StrEnum",
    "mapping_proxy": "from types import MappingProxyType as _MappingProxyType",
    "type_alias": "from typing import TypeAlias as _TypeAlias",
    "annotated": "from typing import Annotated as _Annotated",
    "literal": "from typing import Literal as _Literal",
    "field": "from pydantic import Field as _Field",
    "json_value": "from lib_amazon_api.apis._runtime import FiniteJsonValue as _JsonValue",
    "amazon_datetime": "from lib_amazon_api.apis._runtime import AmazonDatetime as _AmazonDatetime",
    "amazon_decimal": "from lib_amazon_api.apis._runtime import AmazonDecimal as _AmazonDecimal",
    "limits": "from lib_amazon_api.apis._runtime import Limits as _Limits",
    "open_enum": "from lib_amazon_api.apis._runtime import OpenEnum as _OpenEnum",
    "request_model": "from lib_amazon_api.apis._runtime import RequestModel as _RequestModel",
    "response_model": "from lib_amazon_api.apis._runtime import ResponseModel as _ResponseModel",
}


@dataclass(slots=True)
class ModelsModule:
    """Everything ``models.py`` holds.

    Attributes:
        header: The ``@generated`` comment line.
        doc: The module docstring text.
        enums: Enum classes.
        models: Model classes.
        aliases: Alias definitions.
        request_only: Names of the models only requests carry.
        request_side: Names of the models a request can carry (request-only and shared).
        request_rules: Give each model answers carry the tables that hold it to a request model's
            rules in a request body; off for documents that are only parsed.
        required_note: Ends the docstring of a field a lenient model makes optional although its
            model or schema requires it.
    """

    header: str
    doc: str
    enums: list[EnumDecl] = field(default_factory=list[EnumDecl])
    models: list[ModelDecl] = field(default_factory=list[ModelDecl])
    aliases: list[AliasDecl] = field(default_factory=list[AliasDecl])
    request_only: frozenset[str] = frozenset()
    request_side: frozenset[str] = frozenset()
    request_rules: bool = True
    required_note: str = REQUIRED_NOTE


def named_leaves(type_expr: TypeExpr) -> Iterator[Named]:
    """Yield every class a type expression names: as a value, in a list or map, or in a union.

    Examples:
        >>> kinds = UnionOf((ListOf(Named("Item", NamedKind.MODEL)), MapOf(Named("Kind", NamedKind.ENUM)), NONE))
        >>> [leaf.name for leaf in named_leaves(kinds)]
        ['Item', 'Kind']
    """
    if isinstance(type_expr, Named):
        yield type_expr
    elif isinstance(type_expr, ListOf):
        yield from named_leaves(type_expr.item)
    elif isinstance(type_expr, MapOf):
        yield from named_leaves(type_expr.value)
    elif isinstance(type_expr, UnionOf):
        for member in type_expr.members:
            yield from named_leaves(member)


def model_refs(type_expr: TypeExpr) -> set[str]:
    """Return the model class names a type expression names.

    Examples:
        >>> sorted(model_refs(ListOf(Named("Item", NamedKind.MODEL))))
        ['Item']
    """
    return {leaf.name for leaf in named_leaves(type_expr) if leaf.kind is NamedKind.MODEL}


def enum_ref(type_expr: TypeExpr) -> str | None:
    """Return the enum class name a type expression holds (as a value, or in a list or map), or None.

    Examples:
        >>> enum_ref(MapOf(ListOf(Named("Kind", NamedKind.ENUM)))), enum_ref(ListOf(Named("Item", NamedKind.MODEL)))
        ('Kind', None)
    """
    if isinstance(type_expr, Named):
        return type_expr.name if type_expr.kind is NamedKind.ENUM else None
    if isinstance(type_expr, ListOf):
        return enum_ref(type_expr.item)
    if isinstance(type_expr, MapOf):
        return enum_ref(type_expr.value)
    if isinstance(type_expr, UnionOf):
        others = [member for member in type_expr.members if member != NONE]
        return enum_ref(others[0]) if len(others) == 1 else None
    return None


def render_type(type_expr: TypeExpr, *, response: bool, needs: set[str]) -> str:
    """Return the annotation text of a type expression and record the imports it needs.

    Args:
        type_expr: The type.
        response: Render it for decoding an answer: enums as ``_OpenEnum[...]``, and a scalar with
            a response spelling (a date-time) in that spelling.
        needs: Receives import keys.

    Returns:
        The annotation text.

    Examples:
        >>> needs: set[str] = set()
        >>> render_type(MapOf(ListOf(Named("Kind", NamedKind.ENUM))), response=True, needs=needs), sorted(needs)
        ('dict[str, list[_OpenEnum[Kind]]]', ['open_enum'])
        >>> render_type(LiteralOf("2.0"), response=False, needs=needs), render_type(LiteralOf("2.0"), response=True, needs=needs)
        ("_Literal['2.0']", 'str')
        >>> render_type(UnionOf((Named("A", NamedKind.MODEL), Named("B", NamedKind.MODEL)), discriminator="kind"), response=False, needs=needs)
        "_Annotated[A | B, _Field(discriminator='kind')]"
    """
    if isinstance(type_expr, Prim):
        spelled_for_answers = response and type_expr.response_text is not None
        needs.update(type_expr.response_needs if spelled_for_answers else type_expr.needs)
        return type_expr.response_text or type_expr.text if spelled_for_answers else type_expr.text
    if isinstance(type_expr, Named):
        if type_expr.kind is NamedKind.ENUM and response:
            needs.add("open_enum")
            return f"_OpenEnum[{type_expr.name}]"
        return type_expr.name
    if isinstance(type_expr, ListOf):
        return f"list[{render_type(type_expr.item, response=response, needs=needs)}]"
    if isinstance(type_expr, MapOf):
        return f"dict[str, {render_type(type_expr.value, response=response, needs=needs)}]"
    return _render_json_schema_type(type_expr, response=response, needs=needs)


def _render_json_schema_type(type_expr: LiteralOf | UnionOf, *, response: bool, needs: set[str]) -> str:
    """The annotation of a type only JSON Schema documents produce: a const literal or a union."""
    if isinstance(type_expr, LiteralOf):
        if response:
            return "str"
        needs.add("literal")
        return f"_Literal[{type_expr.value!r}]"
    text = " | ".join(render_type(member, response=response, needs=needs) for member in type_expr.members)
    if type_expr.discriminator is None:
        return text
    needs.update({"annotated", "field"})
    return f"_Annotated[{text}, _Field(discriminator={type_expr.discriminator!r})]"


def _render_enum(decl: EnumDecl, needs: set[str]) -> list[str]:
    needs.add("enum")
    lines = [f"class {decl.name}(_StrEnum):"]
    append_docstring(lines, decl.doc or f"Values of {decl.name}.", indent="    ")
    lines.append("")
    for member in decl.members:
        lines.extend(f"    #: {doc_line}".rstrip() for doc_line in docstring_lines(member.doc, width=_LINE - 8))
        # bandit reads a string assigned to a name like NEXT_TOKEN or PASSWORD as a hard-coded
        # secret; here it is the wire value of an enum member (ordersV0 QueryType, shippingV2).
        marker = "  # nosec B105  # noqa: S105 - an enum wire value, not a secret" if _SECRET_LIKE.search(member.name) else ""
        lines.append(f"    {member.name} = {member.value!r}{marker}")
    return lines


def _field_doc(decl: FieldDecl, *, lenient: bool, note: str) -> str:
    """The field's description; on a lenient model it also says, in ``note``, that the model requires the field."""
    if not (lenient and decl.required):
        return decl.doc
    return f"{decl.doc.rstrip()}\n\n{note}" if decl.doc.strip() else note


def _holds_none(type_expr: TypeExpr) -> bool:
    return isinstance(type_expr, UnionOf) and NONE in type_expr.members


def _field_lines(decl: FieldDecl, *, lenient: bool, note: str, defined: set[str], needs: set[str]) -> list[str]:
    """Render one field; ``lenient`` (a response model) makes every field optional and its enums open.

    A request model gives a field with a fixed value (a ``const``) that value as its default.
    """
    must_be_given = decl.required and not lenient
    default = None if lenient else decl.default
    annotation = render_type(decl.type, response=lenient, needs=needs)
    if not must_be_given and not _holds_none(decl.type):
        annotation = f"{annotation} | None"
    if not model_refs(decl.type) <= defined:
        annotation = f'"{annotation}"'
    if default is not None:
        arguments = [f"default={default!r}"]
        plain = f" = {default!r}"
    else:
        arguments = [] if must_be_given else ["default=None"]
        plain = "" if must_be_given else " = None"
    if decl.py_name != decl.json_name:
        arguments += [f"validation_alias={decl.json_name!r}", f"serialization_alias={decl.json_name!r}"]
    if any(argument.startswith("validation_alias") for argument in arguments):
        needs.add("field")
        value = f" = _Field({', '.join(arguments)})"
    else:
        value = plain
    lines = [f"    {decl.py_name}: {annotation}{value}"]
    append_docstring(lines, _field_doc(decl, lenient=lenient, note=note), indent="    ")
    return lines


def _request_rules(decl: ModelDecl, needs: set[str]) -> list[str]:
    """The class constants that hold a response model to a request model's rules in a request body.

    Read by ``RequestBuilder.json_body``; each is a ClassVar on the base, so pydantic takes no field from it.
    """
    lines: list[str] = []
    required = sorted(item.py_name for item in decl.fields if item.required)
    if required:
        lines.append(f"    required_in_requests__ = frozenset({{{', '.join(repr(name) for name in required)}}})")
    enums = [(item.py_name, enum) for item in decl.fields if (enum := enum_ref(item.type)) is not None]
    if enums:
        needs.add("mapping_proxy")
        lines.append(f"    enums_in_requests__ = _MappingProxyType({{{', '.join(f'{name!r}: {enum}' for name, enum in enums)}}})")
    if decl.extra_allowed:
        lines.append("    extra_in_requests__ = True")
    return lines


def _limits_table(decl: ModelDecl, needs: set[str]) -> list[str]:
    """The ``limits_in_requests__`` constant: each field with limits a request is checked against. Read by ``RequestBuilder.json_body``."""
    entries = [f"{item.py_name!r}: {render_limits(item.limits, name='_Limits')}" for item in decl.fields if item.limits is not None and item.limits.checked]
    if not entries:
        return []
    needs.update({"mapping_proxy", "limits"})
    return [f"    limits_in_requests__ = _MappingProxyType({{{', '.join(entries)}}})"]


def _render_model(decl: ModelDecl, *, module: ModelsModule, defined: set[str], needs: set[str]) -> list[str]:
    request_only = decl.name in module.request_only
    base = "_RequestModel" if request_only else "_ResponseModel"
    needs.add("request_model" if request_only else "response_model")
    keyword = ', extra="allow"' if request_only and decl.extra_allowed else ""
    lines = [f"class {decl.name}({base}{keyword}):"]
    append_docstring(lines, decl.doc or f"The {decl.name} object.", indent="    ")
    rules = _request_rules(decl, needs) if module.request_rules and not request_only else []
    constants = rules + (_limits_table(decl, needs) if decl.name in module.request_side else [])
    if constants:
        lines += ["", *constants]
    for item in decl.fields:
        lines.append("")
        lines.extend(_field_lines(item, lenient=not request_only, note=module.required_note, defined=defined, needs=needs))
    return lines


def _dependency_order(models: list[ModelDecl]) -> list[ModelDecl]:
    by_name = {model.name: model for model in models}
    ordered: list[ModelDecl] = []
    state: dict[str, bool] = {}

    def visit(model: ModelDecl) -> None:
        if model.name in state:
            return
        state[model.name] = False
        for item in model.fields:
            for ref in sorted(model_refs(item.type)):
                visit(by_name[ref])
        state[model.name] = True
        ordered.append(model)

    for model in models:
        visit(model)
    return ordered


def _render_alias(decl: AliasDecl, needs: set[str]) -> list[str]:
    needs.add("type_alias")
    lines = [f"{decl.name}: _TypeAlias = {render_type(decl.target, response=False, needs=needs)}"]
    append_docstring(lines, decl.doc, indent="")
    return lines


def _body(module: ModelsModule, needs: set[str]) -> list[str]:
    blocks: list[list[str]] = [_render_enum(decl, needs) for decl in module.enums]
    defined: set[str] = set()
    for model in _dependency_order(module.models):
        # Added after rendering: inside its own body the class name is not bound yet.
        blocks.append(_render_model(model, module=module, defined=defined, needs=needs))
        defined.add(model.name)
    blocks.extend(_render_alias(decl, needs) for decl in module.aliases)
    lines: list[str] = []
    for block in blocks:
        lines += ["", "", *block]
    return lines


def render_models(module: ModelsModule) -> str:
    """Return the source of ``models.py``.

    Args:
        module: What the module holds.

    Returns:
        The source text (not yet formatted).
    """
    needs: set[str] = set()
    body = _body(module, needs)
    names = sorted([decl.name for decl in module.enums] + [decl.name for decl in module.models] + [decl.name for decl in module.aliases])
    lines = [module.header]
    append_docstring(lines, module.doc, indent="")
    lines.append("")
    lines += [_IMPORT_LINES[key] for key in ("datetime", "enum", "mapping_proxy", "annotated", "literal", "type_alias") if key in needs]
    lines.append("")
    lines += [_IMPORT_LINES[key] for key in ("field", "json_value") if key in needs]
    lines.append("")
    lines += [_IMPORT_LINES[key] for key in ("amazon_datetime", "amazon_decimal", "limits", "open_enum", "request_model", "response_model") if key in needs]
    lines += ["", "__all__ = [", *(f"    {name!r}," for name in names), "]"]
    lines += body
    return "\n".join(lines) + "\n"
