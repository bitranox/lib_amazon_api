"""The work behind the command line, one function per command, each over a transport.

The CLI (:mod:`lib_amazon_api.cli`) parses options, builds the transport and renders what these
functions return; nothing here prints. :func:`call_operation` reaches any generated operation by
name: it looks the API up among the generated packages (never an arbitrary module), the
operation among the client's methods, and converts each ``name=value`` text to the parameter's
declared type.
"""

from __future__ import annotations

import datetime
import importlib
import pkgutil
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, ForwardRef, NamedTuple, NotRequired, TypeVar, cast, get_args, get_origin

from pydantic import TypeAdapter, ValidationError
from pydantic_core import to_jsonable_python
from typing_extensions import Format, Unpack, evaluate_forward_ref, get_annotations

from . import apis
from .apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from .apis.catalog_items_2022_04_01.models import Item, SearchCatalogItemsIdentifiersType, SearchCatalogItemsIncludedData
from .apis.listings_items_2021_08_01 import ListingsItems20210801Client
from .apis.listings_items_2021_08_01.models import GetListingsItemIncludedData
from .apis.sellers_v1 import SellersClient
from .config import ConfigurationError
from .domain.errors import ApiError, ParameterValueError
from .domain.marketplaces import resolve_marketplace

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from .apis.catalog_items_2022_04_01.client import SearchCatalogItemsPageParams
    from .application.ports import OperationTransport
    from .config import AmazonSettings

__all__ = [
    "CatalogMatch",
    "CommandError",
    "CommandParam",
    "ListingAsin",
    "MarketplaceStatus",
    "api_names",
    "asins_for_sku",
    "call_operation",
    "catalog_search",
    "health",
    "marketplace_ids",
    "seller_id",
]

_T = TypeVar("_T")
_API_NAME = re.compile(r"[a-z][a-z0-9_]*")
_UNPACKED_PARAMS = re.compile(r"Unpack\[(\w+)\]")
# A number given as text must be written the way JSON writes one: pydantic's lax mode would also
# read "1_0" as 10 and "+5" or "007" as numbers, turning a typo into a different value.
_JSON_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?")
# The names generated clients import only for type checking; their parameter annotations need
# them to resolve at run time.
_ANNOTATION_NAMES: dict[str, object] = {
    "NotRequired": NotRequired,
    "Unpack": Unpack,
    "Sequence": Sequence,
    "Iterator": Iterator,
    "_dt": datetime,
}


class CommandError(ValueError):
    """The command's input cannot be used: an unknown API, operation or parameter, or a value of the wrong type."""


class CommandParam(NamedTuple):
    """One ``NAME=VALUE`` parameter of :func:`call_operation`, the value still text.

    Attributes:
        name: The Python parameter name (``order_id``).
        text: The value as given.
    """

    name: str
    text: str


def marketplace_ids(settings: AmazonSettings, given: Sequence[str]) -> list[str]:
    """Return the marketplace ids a command asks about: the ones ``given``, else the configured ones.

    Args:
        settings: The ``[amazon]`` settings.
        given: Stores by code (``DE``) or marketplace id; empty for the configured ones.

    Returns:
        The marketplace ids, in the order given.

    Raises:
        CommandError: A given store is unknown, or belongs to another region than the configured
            one (the region's host would be asked about a store it does not serve).
        ConfigurationError: Neither a store is given nor one configured.
    """
    ids: list[str] = []
    for item in given:
        try:
            marketplace = resolve_marketplace(item)
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        if settings.region is not None and marketplace.region is not settings.region:
            raise CommandError(f"marketplace {item!r} is in region {marketplace.region.value}, not in the configured region {settings.region.value}")
        ids.append(marketplace.marketplace_id)
    if not given:
        ids = [item.marketplace_id for item in settings.marketplaces()]
    if not ids:
        raise ConfigurationError("no marketplace: pass --marketplace or set [amazon] marketplace_ids")
    return ids


def seller_id(settings: AmazonSettings, *, needed_by: str) -> str:
    """Return the configured selling partner id.

    Args:
        settings: The ``[amazon]`` settings.
        needed_by: What needs it, for the refusal (``asin-for-sku``).

    Raises:
        ConfigurationError: ``[amazon] seller_id`` is not set.
    """
    if not settings.seller_id:
        raise ConfigurationError(f"[amazon] seller_id must be set for {needed_by}")
    return settings.seller_id


def _sent(call: Callable[[], _T]) -> _T:
    """Run ``call``; a value the request builder cannot send (a path naming another resource) becomes a CommandError."""
    try:
        return call()
    except ParameterValueError as exc:
        raise CommandError(str(exc)) from None


@dataclass(frozen=True, slots=True)
class MarketplaceStatus:
    """One marketplace the seller can sell in, from ``getMarketplaceParticipations``.

    Attributes:
        marketplace_id: Amazon's marketplace id.
        name: The marketplace's name.
        country_code: Its country.
        participating: The seller takes part in it.
        store_name: The seller's store name there.
    """

    marketplace_id: str | None
    name: str | None
    country_code: str | None
    participating: bool | None
    store_name: str | None


@dataclass(frozen=True, slots=True)
class ListingAsin:
    """The ASIN a listing has in one marketplace.

    Attributes:
        marketplace_id: The marketplace.
        asin: The ASIN, None while Amazon has not matched the listing to one.
        item_name: The listing's item name.
    """

    marketplace_id: str | None
    asin: str | None
    item_name: str | None


@dataclass(frozen=True, slots=True)
class CatalogMatch:
    """One catalog item found by an identifier in one marketplace.

    Attributes:
        marketplace_id: The marketplace it was found in.
        asin: The item's ASIN.
        item_name: Its name in that marketplace, else in the first marketplace that names it.
    """

    marketplace_id: str
    asin: str | None
    item_name: str | None


def health(transport: OperationTransport) -> tuple[MarketplaceStatus, ...]:
    """Ask Sellers ``getMarketplaceParticipations``: does the authorization work, and where?

    Args:
        transport: The transport.

    Returns:
        Every marketplace in the answer.

    Raises:
        lib_amazon_api.domain.errors.AmazonApiError: The call failed.
    """
    answer = SellersClient(transport).get_marketplace_participations()
    statuses: list[MarketplaceStatus] = []
    for entry in answer.payload or []:
        marketplace, participation = entry.marketplace, entry.participation
        statuses.append(
            MarketplaceStatus(
                marketplace_id=marketplace.id_ if marketplace else None,
                name=marketplace.name if marketplace else None,
                country_code=marketplace.country_code if marketplace else None,
                participating=participation.is_participating if participation else None,
                store_name=entry.store_name,
            )
        )
    return tuple(statuses)


def asins_for_sku(transport: OperationTransport, *, seller_id: str, sku: str, marketplace_ids: Sequence[str]) -> tuple[ListingAsin, ...] | None:
    """Ask Listings Items ``getListingsItem`` for a SKU's ASIN in each marketplace.

    The operation takes one marketplace per call (``marketplaceIds`` has ``maxItems: 1`` in
    Amazon's model), so each marketplace is asked on its own and the summaries are merged.

    Args:
        transport: The transport.
        seller_id: The selling partner id.
        sku: The seller's SKU.
        marketplace_ids: The marketplaces to ask about, each once.

    Returns:
        One entry per summary, each under the marketplace it was asked for; a marketplace that
        answers 404 (no such listing there) has none. None when every marketplace answers 404.

    Raises:
        CommandError: The SKU or the seller id cannot be sent as a path segment.
        lib_amazon_api.domain.errors.AmazonApiError: A call failed otherwise.
    """
    client = ListingsItems20210801Client(transport)
    found: list[ListingAsin] = []
    listed = False
    for marketplace_id in dict.fromkeys(marketplace_ids):
        try:
            item = _sent(
                lambda marketplace_id=marketplace_id: client.get_listings_item(
                    seller_id=seller_id, sku=sku, marketplace_ids=[marketplace_id], included_data=[GetListingsItemIncludedData.SUMMARIES]
                )
            )
        except ApiError as exc:
            if exc.status == HTTPStatus.NOT_FOUND:
                continue
            raise
        listed = True
        found.extend(ListingAsin(marketplace_id=marketplace_id, asin=summary.asin, item_name=summary.item_name) for summary in item.summaries or [])
    return tuple(found) if listed else None


def _item_name(item: Item, marketplace_id: str) -> str | None:
    summaries = [summary for summary in item.summaries or [] if summary.item_name]
    own = [summary.item_name for summary in summaries if summary.marketplace_id == marketplace_id]
    return own[0] if own else summaries[0].item_name if summaries else None


def catalog_search(
    transport: OperationTransport,
    *,
    identifier: str,
    identifier_type: SearchCatalogItemsIdentifiersType,
    marketplace_ids: Sequence[str],
    seller_id: str | None = None,
) -> tuple[CatalogMatch, ...]:
    """Ask Catalog Items ``searchCatalogItems`` for the items carrying one identifier (an EAN, a UPC ...).

    The operation takes one marketplace per call (``marketplaceIds`` has ``maxItems: 1`` in
    Amazon's model), so each marketplace is searched on its own, page after page, and the matches
    are merged.

    Args:
        transport: The transport.
        identifier: The identifier's value.
        identifier_type: Which kind of identifier it is.
        marketplace_ids: The marketplaces to search, each once.
        seller_id: The selling partner id; Amazon requires it for a ``SKU`` search, which is
            refused here without it.

    Returns:
        Every item of every page of each marketplace's answer, in the order of ``marketplace_ids``.

    Raises:
        CommandError: The identifier is empty or holds a comma, which the comma-separated query
            parameter would read as several identifiers, or a ``SKU`` search has no seller id.
        lib_amazon_api.domain.errors.AmazonApiError: A call failed.
    """
    if not identifier.strip():
        raise CommandError("the identifier must not be empty")
    if identifier_type is SearchCatalogItemsIdentifiersType.SKU and not seller_id:
        raise CommandError("a SKU search needs the seller id: set [amazon] seller_id")
    client = CatalogItems20220401Client(transport)

    def search(marketplace_id: str) -> list[CatalogMatch]:
        params: SearchCatalogItemsPageParams = {
            "identifiers": [identifier],
            "identifiers_type": identifier_type,
            "marketplace_ids": [marketplace_id],
            "included_data": [SearchCatalogItemsIncludedData.SUMMARIES],
        }
        if seller_id:
            params["seller_id"] = seller_id
        pages = client.iter_search_catalog_items_pages(**params)
        items = [item for page in pages for item in page.items or []]
        return [CatalogMatch(marketplace_id=marketplace_id, asin=item.asin, item_name=_item_name(item, marketplace_id)) for item in items]

    matches: list[CatalogMatch] = []
    for marketplace_id in dict.fromkeys(marketplace_ids):
        matches.extend(_sent(lambda marketplace_id=marketplace_id: search(marketplace_id)))
    return tuple(matches)


@lru_cache(maxsize=1)
def api_names() -> tuple[str, ...]:
    """Return the name of every generated API package, sorted (``orders_v0``, ``catalog_items_2022_04_01`` ...).

    Examples:
        >>> "orders_v0" in api_names() and "_runtime" not in api_names()
        True
    """
    return tuple(sorted(module.name for module in pkgutil.iter_modules(apis.__path__) if not module.name.startswith("_")))


@dataclass(frozen=True, slots=True)
class _ResolvedApi:
    """One generated API package, found by name: its client and models modules and a client over the transport."""

    client_module: ModuleType
    models_module: ModuleType
    client: object


def _client_of(api: str, transport: OperationTransport) -> _ResolvedApi:
    if not _API_NAME.fullmatch(api) or api not in api_names():
        raise CommandError(f"unknown api {api!r}; the APIs are the package names under lib_amazon_api.apis, for example orders_v0")
    package = importlib.import_module(f"{apis.__name__}.{api}")
    client_class = next(getattr(package, name) for name in cast("list[str]", package.__all__) if name.endswith("Client"))
    return _ResolvedApi(
        client_module=importlib.import_module(f"{apis.__name__}.{api}.client"),
        models_module=importlib.import_module(f"{apis.__name__}.{api}.models"),
        client=cast("Callable[[OperationTransport], object]", client_class)(transport),
    )


def _squashed(name: str) -> str:
    return name.replace("_", "").lower()


def _method_name(client: object, operation: str) -> str:
    candidates = sorted(name for name in dir(type(client)) if not name.startswith(("_", "iter_")) and callable(getattr(client, name)))
    found = [name for name in candidates if _squashed(name) == _squashed(operation)]
    if len(found) == 1:
        return found[0]
    # An operation id the model gives two HTTP methods has one method each, named <id>_<method>.
    per_method = [name for name in candidates if name.rsplit("_", 1)[0].replace("_", "") == _squashed(operation)]
    if per_method:
        raise CommandError(f"operation {operation!r} has one method per HTTP method; name one of: {', '.join(per_method)}")
    raise CommandError(f"unknown operation {operation!r}; this API has: {', '.join(candidates)}")


def _parameter_types(module: ModuleType, models: ModuleType, method: object) -> dict[str, Any]:
    """Return each keyword parameter of ``method`` with its type, read from its ``*Params`` TypedDict.

    The generated modules import the annotation names only for type checking, so the annotations
    are read as text and evaluated against those names plus the module's own.
    """
    annotation = get_annotations(cast("Callable[..., object]", method), format=Format.STRING).get("params", "")
    matched = _UNPACKED_PARAMS.fullmatch(annotation)
    if matched is None:
        return {}
    namespace = {**_ANNOTATION_NAMES, **vars(models), **vars(module)}
    # A TypedDict keeps its keys as ForwardRef objects before Python 3.14 and as text from it on;
    # the FORWARDREF format hands back either, or the object where the name already resolves.
    raw: Mapping[str, object] = get_annotations(getattr(module, matched.group(1)), format=Format.FORWARDREF)
    types: dict[str, Any] = {}
    for name, value in raw.items():
        text = value.__forward_arg__ if isinstance(value, ForwardRef) else value
        try:
            evaluated: Any = evaluate_forward_ref(ForwardRef(text), globals=namespace) if isinstance(text, str) else text
        except NameError as exc:
            # A name the generator imports only for type checking and this table lacks: a defect
            # here, reported as one instead of a traceback.
            raise CommandError(f"cannot read the type of parameter {name!r} ({text}): {exc}") from None
        types[name] = get_args(evaluated)[0] if get_origin(evaluated) is NotRequired else evaluated
    return types


_NOT_CONVERTED = object()


def _attempt(convert: Callable[[], object]) -> object:
    try:
        return convert()
    except ValidationError:
        return _NOT_CONVERTED


def _numbers_written_plainly(value: object, texts: Sequence[str]) -> bool:
    """Whether every number in ``value`` (a value, or a list read from ``texts`` one by one) was written as JSON writes one."""
    values: Sequence[object] = cast("list[object]", value) if isinstance(value, list) else [value]
    numbers = ((item, text) for item, text in zip(values, texts, strict=False) if isinstance(item, (int, float, Decimal)) and not isinstance(item, bool))
    return all(_JSON_NUMBER.fullmatch(text) for _, text in numbers)


def _converted(name: str, text: str, wanted: Any) -> object:
    """Turn ``text`` into a value of type ``wanted``: as JSON, as plain text, or comma-separated.

    A date and time without a timezone is refused here: it names no instant, so it cannot be sent.
    A number read from plain text must be written as JSON writes one (``10``, ``-2.5``, ``1e3``).
    """
    adapter: TypeAdapter[Any] = TypeAdapter(wanted)
    parts = [part.strip() for part in text.split(",") if part.strip()]
    attempts: list[tuple[Callable[[], object], Sequence[str] | None]] = [
        (lambda: adapter.validate_json(text), None),
        (lambda: adapter.validate_python(text), [text]),
        (lambda: adapter.validate_python(parts), parts),
    ]
    for attempt, texts in attempts:
        value = _attempt(attempt)
        if isinstance(value, datetime.datetime) and value.tzinfo is None:
            raise CommandError(f"parameter {name!r}: {text!r} has no timezone; add one, for example 2024-01-01T00:00:00Z")
        if value is not _NOT_CONVERTED and texts is not None and not _numbers_written_plainly(value, texts):
            raise CommandError(f"parameter {name!r}: {text!r} is not a number as JSON writes one, for example 10 or 2.5")
        if value is not _NOT_CONVERTED:
            return value
    raise CommandError(f"parameter {name!r}: {text!r} is not a valid {getattr(wanted, '__name__', wanted)!s}")


def call_operation(transport: OperationTransport, *, api: str, operation: str, params: Sequence[CommandParam]) -> object:
    """Call any generated operation by name, with its parameters given as text.

    Args:
        transport: The transport.
        api: The generated package, for example ``orders_v0``.
        operation: The operation, as Amazon's id (``getOrder``) or as the method (``get_order``).
        params: The parameters; each name is the Python parameter name (``order_id``), each
            value text that is read as JSON when it parses as the parameter's type, else as plain
            text, else as a comma-separated list.

    Returns:
        The decoded answer as JSON-ready data (field names as Amazon spells them), or None.

    Raises:
        CommandError: Unknown API, operation or parameter, a value of the wrong type, or a value
            that cannot be sent (a date and time without a timezone, a path naming another resource).
        lib_amazon_api.domain.errors.AmazonApiError: The call failed.
    """
    resolved = _client_of(api, transport)
    method_name = _method_name(resolved.client, operation)
    method = getattr(resolved.client, method_name)
    types = _parameter_types(resolved.client_module, resolved.models_module, method)
    arguments: dict[str, object] = {}
    for name, text in params:
        if name not in types:
            raise CommandError(f"unknown parameter {name!r} for {method_name}; it takes: {', '.join(sorted(types)) or 'none'}")
        arguments[name] = _converted(name, text, types[name])
    try:
        answer = _sent(lambda: cast("Callable[..., object]", method)(**arguments))
    except TypeError as exc:
        # check_params names a missing required parameter; nothing from the call is in it.
        raise CommandError(str(exc)) from None
    return to_jsonable_python(answer, by_alias=True, exclude_none=True)
