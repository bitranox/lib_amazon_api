"""Swagger 2.0 paths to the generator's operations: parameters, return type, rate, pagination.

Handled: path-item ``parameters`` merged into each operation (the operation's own entry wins),
file-level ``#/parameters/...`` references, ``csv`` and ``multi`` array parameters, header and
body parameters, a greedy path parameter (``x-amazon-spds-greedy-path-parameter``: its value is
a path, so its slashes are kept), ``deprecated``, ``x-amzn-api-sandbox-only`` on the operation
or the path item, answers in ``application/hal+json`` (JSON with HAL's ``_links`` and
``_embedded``; the call then asks for that media type), several 2xx answers (the method decodes
by status; a 2xx without a schema returns None, and so does a 204 even where the model gives
it a schema), and duplicate operation ids.

Method names: ``snake_case(operationId)`` plus a trailing underscore when that is a reserved
name. When one file uses an operationId for more than one path and method (shippingV2
``linkCarrierAccount`` on PUT and POST), every method of that id gets ``_<http method>``
appended (``link_carrier_account_put``, ``link_carrier_account_post``), so the names stay unique
and do not depend on the order of the file.

Refused: any other parameter location or collection format, a request media type other than
``application/json``, an answer media type other than JSON or HAL JSON, and every unknown keyword.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from http import HTTPMethod
from typing import TYPE_CHECKING

from .ir import Limits, ListOf, OperationDecl, ParamDecl, ParamLocation, SuccessResponse, TypeExpr
from .jsonutil import JsonMap, UnhandledConstructError, as_map, check_keys, get_bool, get_list, get_map, get_str, opt_str
from .limits import LIMIT_KEYS, with_limits
from .naming import pascal_case, safe_identifier, snake_case
from .pagination import derive_pagination
from .rates import OVERRIDES, decide_rate, parse_model_rate

if TYPE_CHECKING:
    from .schema import SchemaConverter

__all__ = [
    "HTTP_METHODS",
    "OperationsResult",
    "convert_operations",
]

HTTP_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")

_PATH_ITEM_KEYS = frozenset({*HTTP_METHODS, "parameters", "x-amzn-api-sandbox", "x-amzn-api-sandbox-only"})
_OPERATION_KEYS = frozenset(
    {
        "operationId",
        "tags",
        "summary",
        "description",
        "parameters",
        "responses",
        "consumes",
        "produces",
        "deprecated",
        "x-amzn-api-internal",
        "x-amzn-api-sandbox",
        "x-amzn-api-sandbox-only",
    }
)
_PARAM_KEYS = frozenset(
    {
        "name",
        "in",
        "required",
        "type",
        "format",
        "items",
        "collectionFormat",
        "enum",
        "description",
        "schema",
        "default",
        "x-example",
        "x-examples",
        "x-docgen-enum-table-extension",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
        "pattern",
        "x-amazon-spds-greedy-path-parameter",
    }
)
_RESPONSE_KEYS = frozenset({"description", "headers", "schema", "examples", "x-amzn-api-sandbox", "x-amazon-spds-sandbox-behaviors"})
_JSON_MEDIA = "application/json"
_CONSUMES_MEDIA = frozenset({_JSON_MEDIA})
_PRODUCES_MEDIA = frozenset({_JSON_MEDIA, "application/hal+json"})
_PARAM_SCHEMA_KEYS = ("type", "format", "items", "enum", "x-docgen-enum-table-extension")
_COLLECTIONS = frozenset({"csv", "multi"})


@dataclass(slots=True)
class OperationsResult:
    """Every operation of a file plus what the direction analysis needs.

    Attributes:
        operations: The operations, in model order.
        request_roots: Types that requests carry (body parameters).
        response_roots: Types that answers carry (every response schema, errors included).
        half_pagination: Notes on operations with only one side of a pagination pair.
    """

    operations: list[OperationDecl] = field(default_factory=list[OperationDecl])
    request_roots: list[TypeExpr] = field(default_factory=list[TypeExpr])
    response_roots: list[TypeExpr] = field(default_factory=list[TypeExpr])
    half_pagination: list[str] = field(default_factory=list[str])


@dataclass(frozen=True, slots=True)
class _Context:
    document: JsonMap
    converter: SchemaConverter
    file_name: str
    consumes: tuple[str, ...]
    produces: tuple[str, ...]
    result: OperationsResult


def _media(node: JsonMap, key: str, default: tuple[str, ...], where: str) -> tuple[str, ...]:
    if key not in node:
        return default
    values = tuple(str(item) for item in get_list(node, key, where))
    unknown = sorted(set(values) - (_PRODUCES_MEDIA if key == "produces" else _CONSUMES_MEDIA))
    if unknown:
        raise UnhandledConstructError(where, f"unhandled media type(s) in {key}: {', '.join(unknown)}")
    return values


def _resolve_param(raw: object, ctx: _Context, where: str) -> JsonMap:
    node = as_map(raw, where)
    ref = opt_str(node, "$ref", where)
    if ref is None:
        return node
    prefix = "#/parameters/"
    if not ref.startswith(prefix):
        raise UnhandledConstructError(where, f"unhandled parameter reference {ref!r}")
    return get_map(get_map(ctx.document, "parameters", ref), ref.removeprefix(prefix), ref)


def _merged_params(path_item: JsonMap, operation: JsonMap, ctx: _Context, where: str) -> list[tuple[JsonMap, str]]:
    merged: dict[tuple[str, str], tuple[JsonMap, str]] = {}
    for source, source_where in ((path_item, where.rsplit("/", 1)[0]), (operation, where)):
        for index, raw in enumerate(get_list(source, "parameters", source_where)):
            param_where = f"{source_where}/parameters/{index}"
            node = _resolve_param(raw, ctx, param_where)
            merged[(get_str(node, "name", param_where), get_str(node, "in", param_where))] = (node, param_where)
    return list(merged.values())


@dataclass(frozen=True, slots=True)
class _ParamValue:
    type: TypeExpr
    limits: Limits | None
    collection: str | None = None


def _param_type(node: JsonMap, location: ParamLocation, ctx: _Context, *, owner: str, where: str) -> _ParamValue:
    """The parameter's type, the limits the model declares for its value, and its collection format."""
    name = get_str(node, "name", where)
    if location is ParamLocation.BODY:
        schema_where = f"{where}/schema"
        schema = get_map(node, "schema", where)
        body_type = ctx.converter.type_of(schema, owner=owner, prop=name, where=schema_where)
        return _ParamValue(body_type, ctx.converter.limits_of(schema, body_type, where=schema_where))
    schema = {key: node[key] for key in (*_PARAM_SCHEMA_KEYS, *sorted(LIMIT_KEYS)) if key in node}
    param_type = ctx.converter.type_of(schema, owner=owner, prop=name, where=where)
    limits = ctx.converter.limits_of(schema, param_type, where=where)
    if not isinstance(param_type, ListOf):
        return _ParamValue(param_type, limits)
    collection = opt_str(node, "collectionFormat", where) or "csv"
    if collection not in _COLLECTIONS or (location is not ParamLocation.QUERY and collection != "csv"):
        raise UnhandledConstructError(where, f"unhandled collectionFormat {collection!r} for a {location.value} parameter")
    return _ParamValue(param_type, limits, collection)


def _param(node: JsonMap, ctx: _Context, *, owner: str, where: str) -> ParamDecl:
    check_keys(node, _PARAM_KEYS, where)
    location_text = get_str(node, "in", where)
    try:
        location = ParamLocation(location_text)
    except ValueError:
        raise UnhandledConstructError(where, f"unhandled parameter location {location_text!r}") from None
    required = get_bool(node, "required", where)
    if location is ParamLocation.PATH and not required:
        raise UnhandledConstructError(where, "a path parameter that is not required")
    value = _param_type(node, location, ctx, owner=owner, where=where)
    greedy = get_bool(node, "x-amazon-spds-greedy-path-parameter", where)
    if greedy and location is not ParamLocation.PATH:
        raise UnhandledConstructError(where, "a greedy parameter that is not a path parameter")
    wire_name = get_str(node, "name", where)
    # A body model's limits are its fields', which name them there; the body's own (a list's item
    # count) are named here like any parameter's.
    description = with_limits(opt_str(node, "description", where) or "", value.limits)
    return ParamDecl(
        py_name=safe_identifier(snake_case(wire_name)),
        wire_name=wire_name,
        location=location,
        type=value.type,
        required=required,
        doc=description,
        collection=value.collection,
        greedy=greedy,
        limits=value.limits,
    )


def _params(path_item: JsonMap, operation: JsonMap, ctx: _Context, *, owner: str, where: str) -> tuple[ParamDecl, ...]:
    params = [_param(node, ctx, owner=owner, where=param_where) for node, param_where in _merged_params(path_item, operation, ctx, where)]
    seen: dict[str, str] = {}
    for param in params:
        if param.py_name in seen:
            raise UnhandledConstructError(where, f"parameters {param.wire_name!r} and {seen[param.py_name]!r} both become {param.py_name!r}")
        seen[param.py_name] = param.wire_name
    if sum(1 for param in params if param.location is ParamLocation.BODY) > 1:
        raise UnhandledConstructError(where, "more than one body parameter")
    return tuple([param for param in params if param.required] + [param for param in params if not param.required])


def _responses(operation: JsonMap, ctx: _Context, *, owner: str, where: str) -> tuple[SuccessResponse, ...]:
    """Return every 2xx status with its body type (None: no schema), in model order."""
    responses = get_map(operation, "responses", where)
    success: list[SuccessResponse] = []
    for code, raw in responses.items():
        response_where = f"{where}/responses/{code}"
        response = as_map(raw, response_where)
        check_keys(response, _RESPONSE_KEYS, response_where)
        is_success = code.startswith("2")
        if is_success and not code.isdigit():
            raise UnhandledConstructError(response_where, f"unhandled status code {code!r}")
        response_type: TypeExpr | None = None
        # A 204 answer has no body (RFC 9110, section 15.3.5), whatever schema the model gives it:
        # services cancelReservation and setAppointmentFulfillmentData and three supplySources
        # operations name one, and decoding the empty body with it would fail every call.
        if "schema" in response and code != "204":
            response_type = ctx.converter.type_of(
                get_map(response, "schema", response_where), owner=owner, prop=f"Response{code}", where=f"{response_where}/schema"
            )
            ctx.result.response_roots.append(response_type)
        if is_success:
            success.append(SuccessResponse(status=int(code), body=response_type))
    return tuple(success)


def _summary(operation: JsonMap, description: str, where: str) -> str:
    summary = opt_str(operation, "summary", where)
    if summary:
        return summary
    return description.strip().split("\n\n", 1)[0].strip()


def _operation(path: str, method: str, path_item: JsonMap, ctx: _Context, *, where: str) -> OperationDecl:
    operation = get_map(path_item, method, where)
    op_where = f"{where}/{method}"
    check_keys(operation, _OPERATION_KEYS, op_where)
    operation_id = get_str(operation, "operationId", op_where)
    _media(operation, "consumes", ctx.consumes, op_where)
    produces = _media(operation, "produces", ctx.produces, op_where)
    owner = pascal_case(operation_id)
    params = _params(path_item, operation, ctx, owner=owner, where=op_where)
    ctx.result.request_roots.extend(param.type for param in params if param.location is ParamLocation.BODY)
    success = _responses(operation, ctx, owner=owner, where=op_where)
    first_body = next((response.body for response in success if response.body is not None), None)
    description = opt_str(operation, "description", op_where) or ""
    try:
        model_rate = parse_model_rate(description)
    except ValueError as exc:
        raise UnhandledConstructError(op_where, str(exc)) from None
    probe = derive_pagination(operation_id, params, first_body, ctx.converter.models, where=op_where)
    if probe.pagination is not None and len({response.body for response in success}) > 1:
        raise UnhandledConstructError(op_where, "an operation that pages and answers in more than one shape")
    if probe.half is not None:
        ctx.result.half_pagination.append(probe.half)
    return OperationDecl(
        operation_id=operation_id,
        method_name=safe_identifier(snake_case(operation_id)),
        http_method=HTTPMethod(method.upper()),
        path=path,
        summary=_summary(operation, description, op_where),
        description=description,
        params=params,
        success=success,
        accept=", ".join(produces),
        rate=decide_rate(model_rate, OVERRIDES.get((ctx.file_name, operation_id))),
        deprecated=get_bool(operation, "deprecated", op_where),
        sandbox_only=get_bool(operation, "x-amzn-api-sandbox-only", op_where) or get_bool(path_item, "x-amzn-api-sandbox-only", where),
        pagination=probe.pagination,
    )


def _unique_method_names(operations: list[OperationDecl]) -> list[OperationDecl]:
    counts: dict[str, int] = {}
    for operation in operations:
        counts[operation.method_name] = counts.get(operation.method_name, 0) + 1
    return [replace(op, method_name=f"{op.method_name}_{op.http_method.lower()}") if counts[op.method_name] > 1 else op for op in operations]


def convert_operations(document: JsonMap, converter: SchemaConverter, *, file_name: str) -> OperationsResult:
    """Read every operation of a model file.

    Args:
        document: The parsed model file.
        converter: The schema converter of the same file (it receives the inline classes).
        file_name: The model file's name (the override table's key and the pointer prefix).

    Returns:
        The operations and the roots of the direction analysis.

    Raises:
        UnhandledConstructError: An unhandled construct.
    """
    where = f"{file_name}#"
    result = OperationsResult()
    ctx = _Context(
        document=document,
        converter=converter,
        file_name=file_name,
        consumes=_media(document, "consumes", ("application/json",), where),
        produces=_media(document, "produces", ("application/json",), where),
        result=result,
    )
    for path, raw_item in get_map(document, "paths", where).items():
        item_where = f"{where}/paths/{path.replace('/', '~1')}"
        path_item = as_map(raw_item, item_where)
        check_keys(path_item, _PATH_ITEM_KEYS, item_where)
        for method in HTTP_METHODS:
            if method in path_item:
                result.operations.append(_operation(path, method, path_item, ctx, where=item_where))
    result.operations = _unique_method_names(result.operations)
    return result
