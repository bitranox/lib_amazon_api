"""Render a file's operations as a ``client.py`` module: one method per operation.

Each method takes its parameters as keyword arguments typed by a ``TypedDict``
(``**params: Unpack[...]``): a type checker sees every name and type, the call stays
keyword-only, and an operation with a dozen parameters needs no dozen-argument signature.
:func:`~lib_amazon_api.apis._runtime.check_params` refuses unknown and missing names at run time.

An operation that pages also gets ``iter_<method>_pages``, which follows the next-page token
into the token parameter until the answer carries none.

The limits the model declares for a parameter (or for the body itself) go into one table per
operation, ``_<METHOD>_LIMITS``, keyed by wire name; each builder call passes its entry, and the
builder refuses a value outside it before sending.
"""

from __future__ import annotations

import json
import textwrap
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING

from .ir import ListOf, Named, NamedKind, OperationDecl, PaginationDecl, ParamDecl, ParamLocation, Prim, TypeExpr
from .limits import render_limits
from .render_models import named_leaves, render_type
from .text import LINE_LENGTH, append_docstring, one_paragraph

if TYPE_CHECKING:
    from lib_amazon_api.domain.restricted import RestrictedOperation

__all__ = [
    "ClientModule",
    "render_client",
]

_LINE = LINE_LENGTH
_SOURCE_TEXT = {"model": "from the model", "override": "from the rate-limit page", "default": "no rate stated anywhere; a conservative default"}
_SCALAR_IMPORTS = {
    "amazon_datetime": "from lib_amazon_api.apis._runtime import AmazonDatetime as _AmazonDatetime",
    "amazon_decimal": "from lib_amazon_api.apis._runtime import AmazonDecimal as _AmazonDecimal",
    "datetime": "import datetime as _dt",
    "json_value": "from lib_amazon_api.apis._runtime import FiniteJsonValue as _JsonValue",
    "open_enum": "from lib_amazon_api.apis._runtime import OpenEnum as _OpenEnum",
}
_BUILDER_CALL = {
    ParamLocation.PATH: "path",
    ParamLocation.QUERY: "query",
    ParamLocation.HEADER: "header",
}
_DEFAULT_ACCEPT = "application/json"


@dataclass(frozen=True, slots=True)
class ClientModule:
    """Everything ``client.py`` holds.

    Attributes:
        header: The ``@generated`` comment line.
        doc: The module and class docstring text.
        api: The package name (the operations' ``api`` key).
        class_name: The client class name.
        operations: The operations.
    """

    header: str
    doc: str
    api: str
    class_name: str
    operations: tuple[OperationDecl, ...]


@dataclass(slots=True)
class _Imports:
    runtime_models: set[str]
    typing_models: set[str]
    needs: set[str]
    #: Scalar imports a ``TypeAdapter`` evaluates at import time, so they cannot be typing-only.
    runtime_needs: set[str] = field(default_factory=set[str])


def _constant(operation: OperationDecl) -> str:
    return "_" + operation.method_name.upper()


def _params_class(operation: OperationDecl, *, pages: bool) -> str:
    base = "".join(part.capitalize() for part in operation.method_name.split("_"))
    return f"{base}PageParams" if pages else f"{base}Params"


def _param_annotation(param: ParamDecl, imports: _Imports) -> str:
    text = render_type(param.type, response=False, needs=imports.needs)
    imports.typing_models |= {leaf.name for leaf in named_leaves(param.type)}
    if param.collection is not None and text.startswith("list["):
        imports.needs.add("sequence")
        text = "Sequence[" + text[len("list[") :]
    if param.required:
        return text
    imports.needs.add("not_required")
    return f"NotRequired[{text}]"


def _render_params_classes(operation: OperationDecl, imports: _Imports) -> list[str]:
    lines: list[str] = []
    page_param = operation.pagination.request_param if operation.pagination else None
    groups = [(_params_class(operation, pages=True), "TypedDict", [p for p in operation.params if p.py_name != page_param])] if page_param else []
    full_base = groups[0][0] if groups else "TypedDict"
    full_params = [p for p in operation.params if p.py_name == page_param] if page_param else list(operation.params)
    groups.append((_params_class(operation, pages=False), full_base, full_params))
    for name, base, params in groups:
        lines += ["", "", f"class {name}({base}):"]
        append_docstring(lines, f"Keyword arguments of {operation.method_name}() ({operation.operation_id}).", indent="    ")
        for param in params:
            lines += ["", f"    {param.py_name}: {_param_annotation(param, imports)}"]
            append_docstring(lines, param.doc, indent="    ")
    return lines


def _rate_sentence(operation: OperationDecl) -> str:
    rate = operation.rate
    text = f"Rate limit: {rate.rate:g} requests per second, burst {rate.burst} ({_SOURCE_TEXT[rate.source]})."
    if rate.application_rate is not None:
        text += f" The whole application may send {rate.application_rate:g} requests per second (rate-limit page)."
    return text


def _limited(param: ParamDecl) -> bool:
    return param.limits is not None and param.limits.checked


def _limits_constant(operation: OperationDecl) -> list[str]:
    limited = [(param.wire_name, param.limits) for param in operation.params if _limited(param)]
    entries = [f"{wire_name!r}: {render_limits(limits, name='Limits')}" for wire_name, limits in limited if limits is not None]
    if not entries:
        return []
    return [f"{_constant(operation)}_LIMITS: dict[str, Limits] = {{{', '.join(entries)}}}"]


def _spec_constant(module: ClientModule, operation: OperationDecl) -> list[str]:
    rate = operation.rate
    return [
        f"{_constant(operation)} = OperationSpec(",
        f"    api={module.api!r},",
        f"    operation_id={operation.operation_id!r},",
        f"    method=HTTPMethod.{operation.http_method.name},",
        f"    path={operation.path!r},",
        f"    rate_limit=RateLimitSpec(rate={rate.rate!r}, burst={rate.burst!r}, source=RateSource.{rate.source.upper()}, "
        f"application_rate={rate.application_rate!r}),",
        f"    deprecated={operation.deprecated!r},",
        f"    sandbox_only={operation.sandbox_only!r},",
        *([f"    accept={operation.accept!r},"] if operation.accept != _DEFAULT_ACCEPT else []),
        ")",
        f"{_constant(operation)}_NAMES: frozenset[str] = frozenset({sorted(p.py_name for p in operation.params)!r})",
        f"{_constant(operation)}_REQUIRED: frozenset[str] = frozenset({sorted(p.py_name for p in operation.params if p.required)!r})",
        *_limits_constant(operation),
    ]


def _builder_line(operation: OperationDecl, param: ParamDecl) -> list[str]:
    value = f'params["{param.py_name}"]' if param.required else f'params.get("{param.py_name}")'
    limits = f", limits={_constant(operation)}_LIMITS[{param.wire_name!r}]" if _limited(param) else ""
    if param.location is ParamLocation.BODY:
        if param.required:
            return [f"        builder.json_body({value}{limits})"]
        return [f'        if "{param.py_name}" in params:', f'            builder.json_body(params["{param.py_name}"]{limits})']
    call = _BUILDER_CALL[param.location]
    if param.collection is not None:
        call = f"query_{param.collection}"
    if param.greedy:
        call = "greedy_path"
    keyword = "values" if param.collection is not None else "value"
    return [f"        builder.{call}({param.wire_name!r}, {keyword}={value}{limits})"]


def _return_annotation(operation: OperationDecl, imports: _Imports) -> str:
    if not operation.return_types:
        return "None"
    texts: list[str] = []
    for response_type in operation.return_types:
        texts.append(render_type(response_type, response=True, needs=imports.needs))
        imports.runtime_models |= {leaf.name for leaf in named_leaves(response_type)}
    return " | ".join(texts + (["None"] if operation.may_return_none else []))


def _decoded_types(operation: OperationDecl) -> list[tuple[int | None, TypeExpr]]:
    """The types the method decodes: (None, the first type), then (status, type) for each branch with a body."""
    if not operation.return_types:
        return []
    decoded: list[tuple[int | None, TypeExpr]] = [(None, operation.return_types[0])]
    decoded += [(branch.status, branch.body) for branch in operation.branches if branch.body is not None]
    return decoded


def _adapter_name(operation: OperationDecl, status: int | None) -> str:
    return f"{_constant(operation)}_ADAPTER" + ("" if status is None else f"_{status}")


def _decode_call(operation: OperationDecl, type_expr: TypeExpr, status: int | None, imports: _Imports) -> str:
    exact = "exact_" if operation.exact_numbers else ""
    if isinstance(type_expr, Named) and type_expr.kind is NamedKind.MODEL:
        imports.needs.add(f"decode_{exact}model")
        return f"decode_{exact}model({type_expr.name}, response=response, operation={operation.operation_id!r})"
    imports.needs.add(f"decode_{exact}adapter")
    return f"decode_{exact}adapter({_adapter_name(operation, status)}, response=response, operation={operation.operation_id!r})"


def _decode_lines(operation: OperationDecl, imports: _Imports) -> list[str]:
    decoded = _decoded_types(operation)
    if not decoded:
        return ["        self._transport.call(builder.build())"]
    lines = ["        response = self._transport.call(builder.build())"]
    for branch in operation.branches:
        imports.needs.add("http_status")
        lines.append(f"        if response.status == HTTPStatus.{HTTPStatus(branch.status).name}:")
        lines.append("            return None" if branch.body is None else f"            return {_decode_call(operation, branch.body, branch.status, imports)}")
    lines.append(f"        return {_decode_call(operation, decoded[0][1], None, imports)}")
    return lines


def _args_doc(operation: OperationDecl) -> str:
    if not operation.params:
        return ""
    entries: list[str] = []
    for param in operation.params:
        flag = " (required)" if param.required else ""
        entries.append(f"        * ``{param.py_name}``{flag}: {one_paragraph(param.doc) or 'No description in the model.'}")
    return "Args:\n    **params: The operation's parameters, by keyword:\n\n" + "\n".join(entries)


def _status_list(operation: OperationDecl) -> str:
    typed = [response for response in operation.success if response.body is not None]
    return ", ".join(f"{response.status}: {render_type(response.body, response=False, needs=set())}" for response in typed if response.body is not None)


def _holds_datetime(type_expr: TypeExpr) -> bool:
    """True when a parameter type is a datetime or a list of them (a naive one cannot be sent)."""
    if isinstance(type_expr, Prim):
        return type_expr.text == "_dt.datetime"
    return isinstance(type_expr, ListOf) and _holds_datetime(type_expr.item)


def _raises_doc(operation: OperationDecl) -> str:
    """The ``Raises:`` section: what refuses the input before sending, then what a failed call raises."""
    type_error = "TypeError: An unknown or a missing required keyword argument."
    if any(param.location is ParamLocation.BODY for param in operation.params):
        type_error = (
            "TypeError: An unknown or a missing required keyword argument, or a request body in which a model answers carry too "
            "leaves out a field its model requires, carries a field its model does not declare, or holds a value its enum does not have."
        )
    lines = [type_error]
    paths = [param for param in operation.params if param.location is ParamLocation.PATH]
    checks = (
        ('a path value that is empty, "." or ".."', any(not param.greedy for param in paths)),
        ('a path-valued parameter with an empty, "." or ".." segment', any(param.greedy for param in paths)),
        ("a datetime without a timezone", any(_holds_datetime(param.type) for param in operation.params)),
        ("a comma-separated list value that holds a comma", any(param.collection == "csv" for param in operation.params)),
        ("a value outside a limit the model declares (a RequestLimitError)", operation.checks_limits),
    )
    cases = [text for text, applies in checks if applies]
    if cases:
        lines.append(f"lib_amazon_api.domain.errors.ParameterValueError: A value that cannot be sent (a ValueError): {'; '.join(cases)}.")
    lines.append("lib_amazon_api.domain.errors.AmazonApiError: The call was built and failed; the subclass says how.")
    # Wrapped here, with the hanging indent a Google-style entry needs; the method docstring sits 8 columns in.
    width = _LINE - 16
    wrapped = [text for line in lines for text in textwrap.wrap(line, width=width, initial_indent="    ", subsequent_indent="        ", break_on_hyphens=False)]
    return "Raises:\n" + "\n".join(wrapped)


def _restricted_sentence(row: RestrictedOperation) -> str:
    """Say how the transport sends a restricted operation: with which Restricted Data Token, and when."""
    if not row.automatic:
        return (
            "Amazon lists this operation as restricted: with [amazon.restricted_data] report_documents = true the transport sends it "
            "with a Restricted Data Token for the concrete document path, which the application's roles must allow (needed for a "
            "report that holds personal data); by default it goes with the access token."
        )
    elements = " for the data elements in [amazon.restricted_data] data_elements" if row.takes_data_elements else ""
    return (
        f"Amazon lists this operation as restricted (it returns personal data): the transport sends it with a Restricted Data "
        f"Token{elements}, which the application's roles must allow; [amazon.restricted_data] enabled = false sends it with the "
        "access token."
    )


def _method_doc(operation: OperationDecl) -> str:
    parts = [operation.description.strip() or operation.summary, _rate_sentence(operation)]
    if operation.deprecated:
        parts.append("The model marks this operation deprecated; calling it emits a DeprecationWarning.")
    if operation.restricted is not None:
        parts.append(_restricted_sentence(operation.restricted))
    if operation.sandbox_only:
        parts.append(
            "The model marks this operation sandbox-only: it succeeds only against a sandbox endpoint, "
            "and a transport for production refuses it with SandboxOnlyOperationError before sending."
        )
    args = _args_doc(operation)
    if args:
        parts.append(args)
    returns = "None: the 2xx answer has no body schema." if not operation.return_types else "The decoded 2xx answer."
    if len(operation.return_types) > 1:
        returns = "The decoded 2xx answer; its type follows the HTTP status (" + _status_list(operation) + ")."
    if operation.may_return_none:
        statuses = ", ".join(str(response.status) for response in operation.success if response.body is None)
        returns += f" None for HTTP {statuses}, which has no body."
    parts.append(f"Returns:\n    {returns}")
    parts.append(_raises_doc(operation))
    return "\n\n".join(parts)


def _render_method(operation: OperationDecl, imports: _Imports) -> list[str]:
    returns = _return_annotation(operation, imports)
    lines = ["", f"    def {operation.method_name}(self, **params: Unpack[{_params_class(operation, pages=False)}]) -> {returns}:"]
    append_docstring(lines, _method_doc(operation), indent="        ")
    if operation.deprecated:
        imports.needs.add("warn_deprecated")
        lines.append(f"        warn_deprecated({json.dumps(operation.operation_id)})")
    constant = _constant(operation)
    lines.append(f"        check_params({operation.method_name!r}, params=params, allowed={constant}_NAMES, required={constant}_REQUIRED)")
    lines.append(f"        builder = RequestBuilder({constant})")
    for param in operation.params:
        lines += _builder_line(operation, param)
    lines += _decode_lines(operation, imports)
    return lines


# The tokens a pager sent: an answer naming one of them again would start a cycle (A -> B -> A)
# that asks for the same pages for ever. One short string per page is held; the pages are not.
_PAGER_STATE = ("        token: str | None = None", "        sent: set[str] = set()")


def _render_pages_method(operation: OperationDecl, pagination: PaginationDecl, returns: str, imports: _Imports) -> list[str]:
    path = ".".join(pagination.token_wire_path)
    wire_param = next(p.wire_name for p in operation.params if p.py_name == pagination.request_param)
    lines = ["", f"    def iter_{operation.method_name}_pages(self, **params: Unpack[{_params_class(operation, pages=True)}]) -> Iterator[{returns}]:"]
    if pagination.token_alone:
        # The model says the token goes alone; what the model requires still has to be sent.
        kept = "".join(f'{p.py_name}=params["{p.py_name}"], ' for p in operation.params if p.required and p.py_name != pagination.request_param)
        alone = f" A later page is sent with ``{wire_param}`` and the required parameters only, as the model asks."
    else:
        kept, alone = "**params, ", ""
    doc = (
        f"Yield every page of {operation.method_name}(), following ``{path}`` into ``{wire_param}``.\n\n"
        "Each page is one call, under the same rate limit. Iteration ends when an answer carries no "
        f"next-page token or names one this pager already sent, which ends a cycle of tokens.{alone}\n\n"
        "Args:\n    **params: The parameters of the first call, without the page token.\n\n"
        "Yields:\n    One decoded answer per page.\n\n"
        f"{_raises_doc(operation)}"
    )
    append_docstring(lines, doc, indent="        ")
    call = f"page = self.{operation.method_name}(**params) if token is None else self.{operation.method_name}({kept}{pagination.request_param}=token)"
    if operation.deprecated:
        # The pager warns its own caller once; the method it calls stays quiet, since its warning
        # would point into this module, where Python's default filters hide it.
        imports.needs.add("pager_warned")
        lines += [f"        warn_deprecated({json.dumps(operation.operation_id)})", *_PAGER_STATE, "        while True:"]
        lines += ["            with pager_warned():", f"                {call}"]
    else:
        lines += [*_PAGER_STATE, "        while True:", f"            {call}"]
    lines += [
        "            yield page",
        f"            next_token = _next_token_{operation.method_name}(page)",
        "            if not next_token or next_token in sent:",
        "                return",
        "            sent.add(next_token)",
        "            token = next_token",
    ]
    return lines


def _render_token_function(operation: OperationDecl, pagination: PaginationDecl, returns: str) -> list[str]:
    lines = ["", "", f"def _next_token_{operation.method_name}(page: {returns}) -> str | None:"]
    lines.append(f'    """Return ``{".".join(pagination.token_wire_path)}`` of a page, or None."""')
    current = "page"
    for index, attribute in enumerate(pagination.token_steps[:-1], start=1):
        lines += [f"    step_{index} = {current}.{attribute}", f"    if step_{index} is None:", "        return None"]
        current = f"step_{index}"
    lines.append(f"    return {current}.{pagination.token_steps[-1]}")
    return lines


def _render_class(module: ClientModule, imports: _Imports) -> tuple[list[str], list[str]]:
    lines = ["", "", f"class {module.class_name}:"]
    append_docstring(lines, module.doc, indent="    ")
    lines += [
        "",
        "    def __init__(self, transport: OperationTransport) -> None:",
        '        """Create the client.',
        "",
        "        Args:",
        "            transport: Sends the calls; build one with lib_amazon_api.composition.",
        '        """',
        "        self._transport = transport",
    ]
    helpers: list[str] = []
    for operation in module.operations:
        lines += _render_method(operation, imports)
        if operation.pagination is not None:
            returns = _return_annotation(operation, imports)
            imports.needs.add("iterator")
            lines += _render_pages_method(operation, operation.pagination, returns, imports)
            helpers += _render_token_function(operation, operation.pagination, returns)
    return lines, helpers


def _adapter_lines(module: ClientModule, imports: _Imports) -> list[str]:
    lines: list[str] = []
    for operation in module.operations:
        for status, response_type in _decoded_types(operation):
            if isinstance(response_type, Named) and response_type.kind is NamedKind.MODEL:
                continue
            imports.needs.add("type_adapter")
            text = render_type(response_type, response=True, needs=imports.runtime_needs)
            imports.runtime_models |= {leaf.name for leaf in named_leaves(response_type)}
            lines.append(f"{_adapter_name(operation, status)} = TypeAdapter({text})")
    return lines


def _import_lines(imports: _Imports) -> list[str]:
    lines = ["from __future__ import annotations", ""]
    lines.append("from http import HTTPMethod, HTTPStatus" if "http_status" in imports.needs else "from http import HTTPMethod")
    lines.append("from typing import TYPE_CHECKING")
    lines.append("")
    if "type_adapter" in imports.needs:
        # A TypeAdapter evaluates its type at import time, so its names must exist at run time.
        lines.append("from pydantic import TypeAdapter")
        lines += [_SCALAR_IMPORTS[key] for key in sorted(_SCALAR_IMPORTS) if key in imports.runtime_needs]
    lines.append("from typing_extensions import TypedDict")
    lines.append("")
    optional = ("Limits", "decode_model", "decode_adapter", "decode_exact_model", "decode_exact_adapter", "warn_deprecated", "pager_warned")
    runtime = sorted({"RequestBuilder", "check_params"} | {name for name in optional if name in imports.needs})
    lines.append(f"from lib_amazon_api.apis._runtime import {', '.join(runtime)}")
    lines.append("from lib_amazon_api.application.operations import OperationSpec")
    lines.append("from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource")
    if imports.runtime_models:
        lines.append(f"from .models import {', '.join(sorted(imports.runtime_models))}")
    lines += ["", "if TYPE_CHECKING:"]
    collections = sorted(name for key, name in (("iterator", "Iterator"), ("sequence", "Sequence")) if key in imports.needs)
    if collections:
        lines.append(f"    from collections.abc import {', '.join(collections)}")
    if "not_required" in imports.needs:
        lines.append("    from typing import NotRequired")
    # Unpack of a TypedDict for **kwargs (PEP 692) is in typing from 3.12; 3.11 needs typing_extensions.
    lines.append("    from typing_extensions import Unpack")
    lines.append("    from lib_amazon_api.application.ports import OperationTransport")
    lines += [f"    {_SCALAR_IMPORTS[key]}" for key in sorted(_SCALAR_IMPORTS) if key in imports.needs and key not in imports.runtime_needs]
    typing_only = sorted(imports.typing_models - imports.runtime_models)
    if typing_only:
        lines.append(f"    from .models import {', '.join(typing_only)}")
    return lines


def render_client(module: ClientModule) -> str:
    """Return the source of ``client.py``.

    Args:
        module: What the module holds.

    Returns:
        The source text (not yet formatted).
    """
    imports = _Imports(runtime_models=set(), typing_models=set(), needs=set())
    params_classes: list[str] = []
    for operation in module.operations:
        params_classes += _render_params_classes(operation, imports)
    class_lines, helpers = _render_class(module, imports)
    adapters = _adapter_lines(module, imports)
    constants: list[str] = []
    for operation in module.operations:
        constants += ["", *_spec_constant(module, operation)]
        if any(_limited(param) for param in operation.params):
            imports.needs.add("Limits")
    exported = sorted(
        [module.class_name]
        + [_params_class(op, pages=False) for op in module.operations]
        + [_params_class(op, pages=True) for op in module.operations if op.pagination]
    )
    lines = [module.header]
    append_docstring(lines, module.doc, indent="")
    lines += ["", *_import_lines(imports), "", "__all__ = [", *(f"    {name!r}," for name in exported), "]"]
    lines += constants + adapters + params_classes + class_lines + helpers
    return "\n".join(lines) + "\n"
