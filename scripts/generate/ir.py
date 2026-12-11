"""The generator's intermediate form: what one model file becomes, before it is rendered.

Reading (``schema.py``, ``operations.py``) produces these values; rendering (``render.py``)
only formats them. Type expressions know their own Python spelling and which runtime names they
need imported, so the rendered modules import exactly what they use.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, TypeAlias

if TYPE_CHECKING:
    from .rates import RateDecision

__all__ = [
    "AliasDecl",
    "EnumDecl",
    "EnumMember",
    "FieldDecl",
    "ListOf",
    "MapOf",
    "ModelDecl",
    "Named",
    "NamedKind",
    "OperationDecl",
    "PaginationDecl",
    "ParamDecl",
    "ParamLocation",
    "Prim",
    "SuccessResponse",
    "TypeExpr",
]


@dataclass(frozen=True, slots=True)
class Prim:
    """A builtin or imported scalar type.

    Attributes:
        text: Its spelling in the generated module, for example ``str`` or ``_dt.datetime``.
        needs: Import keys the spelling depends on (``datetime``, ``json_value``).
        response_text: Its spelling where an answer is decoded, when that differs (a date-time
            reads Amazon's non-ISO form there too); None when ``text`` serves both directions.
        response_needs: Import keys ``response_text`` depends on.
    """

    text: str
    needs: frozenset[str] = frozenset()
    response_text: str | None = None
    response_needs: frozenset[str] = frozenset()


class NamedKind(StrEnum):
    """What a name in the generated models module stands for."""

    MODEL = "model"
    ENUM = "enum"


@dataclass(frozen=True, slots=True)
class Named:
    """A model or enum class of the generated module.

    Attributes:
        name: The class name.
        kind: Model or enum.
    """

    name: str
    kind: NamedKind


@dataclass(frozen=True, slots=True)
class ListOf:
    """A JSON array.

    Attributes:
        item: The element type.
    """

    item: TypeExpr


@dataclass(frozen=True, slots=True)
class MapOf:
    """A JSON object used as a map (``additionalProperties``).

    Attributes:
        value: The value type.
    """

    value: TypeExpr


TypeExpr: TypeAlias = Prim | Named | ListOf | MapOf


@dataclass(frozen=True, slots=True)
class EnumMember:
    """One member of a generated enum.

    Attributes:
        name: The Python member name.
        value: The wire value.
        doc: Its description (from ``x-docgen-enum-table-extension``), possibly empty.
    """

    name: str
    value: str
    doc: str = ""


@dataclass(frozen=True, slots=True)
class EnumDecl:
    """A generated ``StrEnum`` class.

    Attributes:
        name: The class name.
        doc: The description.
        members: The members in model order.
        origin: The JSON pointer it was read from.
    """

    name: str
    doc: str
    members: tuple[EnumMember, ...]
    origin: str


@dataclass(frozen=True, slots=True)
class FieldDecl:
    """One field of a generated model.

    Attributes:
        py_name: The attribute name.
        json_name: The wire name.
        type: The field type.
        required: True when the model lists the field as required.
        doc: Its description.
    """

    py_name: str
    json_name: str
    type: TypeExpr
    required: bool
    doc: str


@dataclass(frozen=True, slots=True)
class ModelDecl:
    """A generated pydantic model.

    Attributes:
        name: The class name.
        doc: The description.
        fields: The fields in model order.
        origin: The JSON pointer it was read from.
        extra_allowed: The schema has ``additionalProperties`` beside its properties, so even a
            request model keeps fields it does not declare.
    """

    name: str
    doc: str
    fields: tuple[FieldDecl, ...]
    origin: str
    extra_allowed: bool = False


@dataclass(frozen=True, slots=True)
class AliasDecl:
    """A definition that is only another type (a string, an array of a model ...).

    Attributes:
        name: The alias name.
        doc: The description.
        target: The type it stands for, fully expanded.
    """

    name: str
    doc: str
    target: TypeExpr


class ParamLocation(StrEnum):
    """Where a parameter travels."""

    PATH = "path"
    QUERY = "query"
    HEADER = "header"
    BODY = "body"


@dataclass(frozen=True, slots=True)
class ParamDecl:
    """One parameter of an operation.

    Attributes:
        py_name: The keyword name of the generated method.
        wire_name: The name on the wire.
        location: Path, query, header or body.
        type: The value type (for an array parameter, the whole sequence).
        required: True when the model requires it.
        doc: Its description.
        collection: ``csv`` or ``multi`` for an array query parameter, else None.
        greedy: A path parameter whose value is itself a path (its slashes are kept).
    """

    py_name: str
    wire_name: str
    location: ParamLocation
    type: TypeExpr
    required: bool
    doc: str
    collection: str | None = None
    greedy: bool = False


@dataclass(frozen=True, slots=True)
class PaginationDecl:
    """How one operation pages.

    Attributes:
        request_param: The parameter that takes the token (its ``py_name``).
        token_wire_path: The wire names from the response root down to the next-page token.
        token_steps: The fields' ``py_name`` along that path. Every step may be None: the path
            runs through response models, whose fields are all optional.
        token_alone: The token parameter's description says the token goes alone ("as the only
            parameter"): a later page sends it with the required parameters only.
    """

    request_param: str
    token_wire_path: tuple[str, ...]
    token_steps: tuple[str, ...]
    token_alone: bool = False


@dataclass(frozen=True, slots=True)
class SuccessResponse:
    """One 2xx answer of an operation.

    Attributes:
        status: The HTTP status.
        body: Its body type, or None when the model gives it no schema.
    """

    status: int
    body: TypeExpr | None


@dataclass(frozen=True, slots=True)
class OperationDecl:
    """One operation and the method that calls it.

    Attributes:
        operation_id: Amazon's operation id.
        method_name: The generated method name.
        http_method: The HTTP method in upper case.
        path: The path template.
        summary: The first sentence or summary.
        description: The description with the usage-plan table.
        params: The parameters, required first.
        rate: The effective usage plan.
        success: Every 2xx status with its body type (None: no schema), in model order.
        accept: The ``accept`` header value (the media types the model says it produces).
        deprecated: The model marks it deprecated.
        sandbox_only: The model marks it sandbox-only.
        pagination: How it pages, or None.
    """

    operation_id: str
    method_name: str
    http_method: str
    path: str
    summary: str
    description: str
    params: tuple[ParamDecl, ...]
    rate: RateDecision
    success: tuple[SuccessResponse, ...] = ()
    accept: str = "application/json"
    deprecated: bool = False
    sandbox_only: bool = False
    pagination: PaginationDecl | None = None

    @property
    def return_types(self) -> tuple[TypeExpr, ...]:
        """The distinct 2xx body types, in model order."""
        found: list[TypeExpr] = []
        for response in self.success:
            if response.body is not None and response.body not in found:
                found.append(response.body)
        return tuple(found)

    @property
    def branches(self) -> tuple[SuccessResponse, ...]:
        """The 2xx answers decoded apart from the first body type, each by its own status, in model order."""
        primary = self.return_types[0] if self.return_types else None
        return tuple(response for response in self.success if response.body is None or response.body != primary)

    @property
    def may_return_none(self) -> bool:
        """True when a 2xx answer without a body schema exists beside one with a schema."""
        return bool(self.return_types) and any(response.body is None for response in self.success)
