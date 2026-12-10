"""Derive how an operation pages: the token parameter and the next-page token in its answer.

The models follow about 16 conventions (docs/systemdesign/sp-api-facts.md, section 8), so no
single name works. The pair is derived per operation from the schema:

- request side: the one query parameter whose name ends in ``token`` or is one of the response
  names below (idempotency tokens and ``requestToken`` excluded);
- response side: the one string property named ``nextToken``, ``NextToken``, ``nextPageToken`` or
  ``nextTokenForLineItems`` reachable from the 2xx model through nested objects (not arrays), at
  most four levels deep.

When the token parameter's description says the token goes alone ("include this token as the
only parameter", "Specifying nextToken with any other parameters will cause the request to
fail": Reports getReports, Feeds getFeeds, three A+ Content operations), the pager sends a later
page with the token and the parameters the model requires only (A+ Content requires its
``marketplaceId`` and path parameters; the description cannot drop what the model requires).

Both found once: the operation pages. Either side found more than once: refused. Only one side
found: the operation gets no pager, and the generator's report names it. Across the 73 models
that leaves four operations without one, each for a reason a pager cannot cover: support
listCases takes its token in the POST body; Data Kiosk getQuery, fulfillmentInboundV0
getShipmentItemsByShipmentId and promotions getPromotion answer with a token that another
operation takes (createQuery's body, getShipmentItems with ``QueryType=NEXT_TOKEN``,
getSelection's ``paginationToken``). ``nextTokenForLineItems`` pages through the line items of
one record (financeRemittance getRemittance, financesInvoices getInvoice): each page is the same
record with the next line items.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .ir import ModelDecl, Named, NamedKind, PaginationDecl, ParamDecl, ParamLocation, Prim, TypeExpr
from .jsonutil import UnhandledConstructError

__all__ = [
    "TOKEN_RESPONSE_NAMES",
    "PaginationProbe",
    "derive_pagination",
]

#: Property names that carry the next page's token in an answer.
TOKEN_RESPONSE_NAMES = frozenset({"nextToken", "NextToken", "nextPageToken", "nextTokenForLineItems"})
_MAX_DEPTH = 4
# How a token parameter's description says the token must be sent without the other parameters.
_TOKEN_ALONE = re.compile(r"as the only parameter|with any other parameters?\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class PaginationProbe:
    """What was found for one operation.

    Attributes:
        pagination: The pair, when both sides were found.
        half: A note when only one side was found, else None.
    """

    pagination: PaginationDecl | None
    half: str | None = None


def _token_params(params: tuple[ParamDecl, ...]) -> list[ParamDecl]:
    found: list[ParamDecl] = []
    for param in params:
        lowered = param.wire_name.lower()
        named = lowered.endswith("token") or param.wire_name in TOKEN_RESPONSE_NAMES
        if param.location is ParamLocation.QUERY and named and "idempotency" not in lowered and lowered != "requesttoken":
            found.append(param)
    return found


def _token_paths(model: ModelDecl, models: dict[str, ModelDecl], seen: frozenset[str]) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    """Return (wire path, attribute names) of every token property below ``model``."""
    paths: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    if len(seen) > _MAX_DEPTH:
        return paths
    for field in model.fields:
        step = field.py_name
        if field.json_name in TOKEN_RESPONSE_NAMES and isinstance(field.type, Prim) and field.type.text == "str":
            paths.append(((field.json_name,), (step,)))
        elif isinstance(field.type, Named) and field.type.kind is NamedKind.MODEL and field.type.name not in seen:
            child = models[field.type.name]
            for wire, steps in _token_paths(child, models, seen | {child.name}):
                paths.append(((field.json_name, *wire), (step, *steps)))
    return paths


def derive_pagination(
    operation_id: str, params: tuple[ParamDecl, ...], return_type: TypeExpr | None, models: dict[str, ModelDecl], *, where: str
) -> PaginationProbe:
    """Find the (request parameter, response path) pair of one operation.

    Args:
        operation_id: The operation id, for notes.
        params: Its parameters.
        return_type: Its 2xx body type.
        models: Every model of the file by class name.
        where: The operation's JSON pointer, for a refusal.

    Returns:
        The pair, or a note that only one side exists, or neither.

    Raises:
        UnhandledConstructError: More than one candidate on either side.
    """
    request = _token_params(params)
    response: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    if isinstance(return_type, Named) and return_type.kind is NamedKind.MODEL:
        response = _token_paths(models[return_type.name], models, frozenset({return_type.name}))
    if len(request) > 1 or len(response) > 1:
        names = [param.wire_name for param in request] + [".".join(path) for path, _ in response]
        raise UnhandledConstructError(where, f"ambiguous pagination candidates: {', '.join(names)}")
    if request and response:
        wire, steps = response[0]
        alone = _TOKEN_ALONE.search(request[0].doc) is not None
        return PaginationProbe(PaginationDecl(request_param=request[0].py_name, token_wire_path=wire, token_steps=steps, token_alone=alone))
    if request:
        return PaginationProbe(None, half=f"{operation_id}: token parameter {request[0].wire_name} but no next-page token in the answer")
    if response:
        return PaginationProbe(None, half=f"{operation_id}: next-page token {'.'.join(response[0][0])} but no token parameter")
    return PaginationProbe(None)
