"""The SP-API commands of the command line, loaded only when one of them runs.

``health``, ``call``, ``asin-for-sku`` and ``catalog-search`` read the ``[amazon]`` settings, build
a transport and hand the work to :mod:`lib_amazon_api.commands`; this module only parses and
renders. The root group in :mod:`lib_amazon_api.cli` registers a stand-in for each and imports this
module the first time one of them runs or shows its help, so ``--version``, ``--help`` and ``info``
never pay for the generated clients, the transport and the configuration imported here.

The ``--json`` envelope and the exit codes are described in :mod:`lib_amazon_api.cli`.

Contents:
    cli_health, cli_call, cli_asin_for_sku, cli_catalog_search: The SP-API commands.
"""

from __future__ import annotations

import json
import warnings
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, NoReturn, TypeVar

import rich_click as click

from ..apis.catalog_items_2022_04_01.models import SearchCatalogItemsIdentifiersType
from ..commands import (
    CatalogMatch,
    CommandError,
    CommandParam,
    ListingAsin,
    asins_for_sku,
    call_operation,
    catalog_search,
    health,
    marketplace_ids,
    seller_id,
)
from ..composition import create_transport
from ..config import ConfigurationError, load_settings
from ..domain.errors import AmazonApiError, ApiError, AuthenticationError, DocumentError
from ..typed_click import argument, option
from . import CLICK_CONTEXT_SETTINGS, EXIT_ERROR, EXIT_NO, EXIT_YES, CliContext, CliEnvironment

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..adapters.sp_api_transport import SpApiTransport
    from ..config import AmazonSettings

__all__ = [
    "cli_asin_for_sku",
    "cli_call",
    "cli_catalog_search",
    "cli_health",
]

_IDENTIFIER_TYPES = [member.value for member in SearchCatalogItemsIdentifiersType]
_T = TypeVar("_T")


def _shown(text: str) -> str:
    """Return ``text`` with every non-printable character replaced by ``?``.

    Item names, store names and Amazon's error messages come from the answer; a terminal would
    act on an escape sequence among them (set its title, clear the screen).

    Examples:
        >>> _shown("Widget\x1b]0;title\x07 \x9b2J")
        'Widget?]0;title? ?2J'
    """
    return "".join(char if char.isprintable() else "?" for char in text)


def _shown_json(data: object) -> str:
    """Return ``data`` as indented JSON in which every non-printable character is a ``\\uXXXX`` escape.

    Outside its strings the text holds only spaces and newlines, so the result is still the same JSON.

    Examples:
        >>> print(_shown_json({"name": "a\x9bb"}))
        {
          "name": "a\\u009bb"
        }
    """
    text = json.dumps(data, indent=2, ensure_ascii=False)
    return "".join(char if char.isprintable() or char in " \n" else f"\\u{ord(char):04x}" for char in text)


@dataclass(frozen=True, slots=True)
class _ErrorDetail:
    """The ``error`` member of a failed envelope."""

    type: str
    message: str
    status: int | None = None

    @classmethod
    def of(cls, error: BaseException, *, message: str | None = None) -> _ErrorDetail:
        status = error.status if isinstance(error, (ApiError, AuthenticationError, DocumentError)) else None
        return cls(type=type(error).__name__, message=str(error) if message is None else message, status=status)


@dataclass(frozen=True, slots=True)
class _Envelope:
    """The one JSON object a ``--json`` command prints: ``ok``, ``command``, ``data``, ``skipped``, and ``error`` on failure."""

    command: str
    data: object
    error: _ErrorDetail | None = None
    skipped: tuple[str, ...] = ()

    def dumped(self) -> str:
        envelope: dict[str, object] = {"ok": self.error is None, "command": self.command, "data": self.data, "skipped": list(self.skipped)}
        if self.error is not None:
            detail: dict[str, object] = {"type": self.error.type, "message": self.error.message}
            if self.error.status is not None:
                detail["status"] = self.error.status
            envelope["error"] = detail
        # ASCII only: every character outside it is a \uXXXX escape, so the envelope stays
        # parseable through any stdout encoding (a Windows code page, an emoji outside the BMP) and
        # a terminal never sees a raw control or direction mark from Amazon's answer.
        return json.dumps(envelope, ensure_ascii=True)


def _envelope(command: str, *, data: object, error: BaseException | None = None) -> str:
    return _Envelope(command=command, data=data, error=None if error is None else _ErrorDetail.of(error)).dumped()


class _JsonCommand(click.RichCommand):
    """A command whose usage errors, under ``--json``, are an envelope on stdout like every other failure."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        """Parse ``args``; a usage error under ``--json`` prints an envelope and exits with :data:`EXIT_ERROR`."""
        # click's parser consumes the list it is handed; the lenient re-read needs the whole line.
        line = list(args)
        try:
            return super().parse_args(ctx, args)
        except click.UsageError as exc:
            if not self._wants_json(line):
                raise
            _usage_envelope(ctx, exc)

    def invoke(self, ctx: click.Context) -> object:
        """Run the callback; a usage error it raises under ``--json`` prints an envelope."""
        try:
            return super().invoke(ctx)
        except click.UsageError as exc:
            if not ctx.params.get("as_json"):
                raise
            _usage_envelope(ctx, exc)

    def _wants_json(self, args: list[str]) -> bool:
        # The line was refused, so its options are read again leniently: a "--json" that is the
        # value of another option is not the flag.
        probe = self.make_context(self.name, list(args), resilient_parsing=True)
        return bool(probe.params.get("as_json"))


def _usage_envelope(ctx: click.Context, error: click.UsageError) -> NoReturn:
    click.echo(_Envelope(command=ctx.info_name or "", data=None, error=_ErrorDetail.of(error, message=error.format_message())).dumped())
    ctx.exit(EXIT_ERROR)


def _guarded(ctx: click.Context, *, as_json: bool, work: Callable[[AmazonSettings, SpApiTransport], _T]) -> _T:
    """Run ``work`` with the settings and a transport closed afterwards.

    A typed failure becomes one stderr line (or a JSON envelope) and :data:`EXIT_ERROR`.
    Warnings raised meanwhile (a deprecated operation) are printed to stderr, never to stdout.
    """
    found = ctx.find_object(CliContext)
    environment = found.environment if found is not None else CliEnvironment()
    read_settings = environment.settings or load_settings
    build_transport = environment.transports or create_transport
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        try:
            settings = read_settings()
            with build_transport(settings) as transport:
                return work(settings, transport)
        except (AmazonApiError, ConfigurationError, CommandError) as exc:
            if as_json:
                click.echo(_envelope(ctx.info_name or "", data=None, error=exc))
            else:
                click.echo(f"error: {type(exc).__name__}: {_shown(str(exc))}", err=True)
            ctx.exit(EXIT_ERROR)
        finally:
            for warning in caught:
                click.echo(f"warning: {_shown(str(warning.message))}", err=True)


@dataclass(frozen=True, slots=True)
class _Outcome:
    """What a command found: its JSON data, whether the answer is yes, and how to print it for a person."""

    data: object
    answer_is_yes: bool
    human: Callable[[], None]


def _finish(ctx: click.Context, outcome: _Outcome, *, as_json: bool) -> None:
    if as_json:
        click.echo(_envelope(ctx.info_name or "", data=outcome.data))
    else:
        outcome.human()
    ctx.exit(EXIT_YES if outcome.answer_is_yes else EXIT_NO)


_json_option = option(
    "--json", "as_json", is_flag=True, default=False, help="Print one JSON envelope {ok, command, data, skipped} on stdout; skipped is always empty"
)
_marketplace_option = option(
    "--marketplace",
    "-m",
    "marketplaces",
    multiple=True,
    help="A store by code (DE, DE-NONAMAZON) or marketplace id of the configured region; repeat for several. Default: [amazon] marketplace_ids",
)


@click.command("health", cls=_JsonCommand, context_settings=CLICK_CONTEXT_SETTINGS)
@_json_option
@click.pass_context
def cli_health(ctx: click.Context, *, as_json: bool) -> None:
    """Check the credentials: list the marketplaces the seller takes part in (Sellers getMarketplaceParticipations).

    Exit 0 when at least one marketplace answers as participating, 1 when none does, 2 on an error.
    """
    statuses = _guarded(ctx, as_json=as_json, work=lambda _, transport: health(transport))

    def human() -> None:
        for status in statuses:
            state = "participating" if status.participating else "not participating"
            click.echo(_shown(f"{status.marketplace_id or '-'}  {status.country_code or '-'}  {status.name or '-'}  {state}"))

    data = [asdict(status) for status in statuses]
    _finish(ctx, _Outcome(data=data, answer_is_yes=any(status.participating for status in statuses), human=human), as_json=as_json)


def _split_param(text: str) -> CommandParam:
    name, separator, value = text.partition("=")
    if not separator or not name.strip():
        raise click.BadParameter(f"{text!r} is not NAME=VALUE", param_hint="--param")
    return CommandParam(name=name.strip(), text=value)


@click.command("call", cls=_JsonCommand, context_settings=CLICK_CONTEXT_SETTINGS)
@argument("api")
@argument("operation")
@option("--param", "-p", "params", multiple=True, help="A parameter as NAME=VALUE (order_id=123-...); repeat for several")
@_json_option
@click.pass_context
def cli_call(ctx: click.Context, *, api: str, operation: str, params: tuple[str, ...], as_json: bool) -> None:
    """Call any operation: API is a package under lib_amazon_api.apis (orders_v0), OPERATION its id (getOrder) or method (get_order).

    A VALUE is read as JSON when it parses as the parameter's type, else as text, else as a
    comma-separated list. The answer is printed as JSON. Exit 0 on success, 2 on an error.
    """
    pairs = [_split_param(text) for text in params]
    data = _guarded(ctx, as_json=as_json, work=lambda _, transport: call_operation(transport, api=api, operation=operation, params=pairs))
    _finish(ctx, _Outcome(data=data, answer_is_yes=True, human=lambda: click.echo(_shown_json(data))), as_json=as_json)


@click.command("asin-for-sku", cls=_JsonCommand, context_settings=CLICK_CONTEXT_SETTINGS)
@argument("sku")
@_marketplace_option
@_json_option
@click.pass_context
def cli_asin_for_sku(ctx: click.Context, *, sku: str, marketplaces: tuple[str, ...], as_json: bool) -> None:
    """Print the ASIN of one of your SKUs in each marketplace (Listings Items getListingsItem; needs [amazon] seller_id).

    Lists only the marketplaces that have the listing; one that answers "not found" is left out.
    Exit 0 when an ASIN is found, 1 when the listing is unknown or has none yet, 2 on an error.
    """

    def work(settings: AmazonSettings, transport: SpApiTransport) -> tuple[ListingAsin, ...] | None:
        seller = seller_id(settings, needed_by="asin-for-sku")
        return asins_for_sku(transport, seller_id=seller, sku=sku, marketplace_ids=marketplace_ids(settings, given=marketplaces))

    found = _guarded(ctx, as_json=as_json, work=work)
    listings = found or ()

    def human() -> None:
        if found is None:
            click.echo(_shown(f"no listing with SKU {sku}"))
        for listing in listings:
            click.echo(_shown(f"{listing.marketplace_id or '-'}  {listing.asin or '(no ASIN yet)'}  {listing.item_name or ''}".rstrip()))

    data = None if found is None else [asdict(listing) for listing in listings]
    _finish(ctx, _Outcome(data=data, answer_is_yes=any(listing.asin for listing in listings), human=human), as_json=as_json)


@click.command("catalog-search", cls=_JsonCommand, context_settings=CLICK_CONTEXT_SETTINGS)
@option("--identifier", "-i", required=True, help="The identifier's value, for example an EAN")
@option("--type", "-t", "identifier_type", type=click.Choice(_IDENTIFIER_TYPES), default="EAN", show_default=True, help="Which kind of identifier")
@_marketplace_option
@_json_option
@click.pass_context
def cli_catalog_search(ctx: click.Context, *, identifier: str, identifier_type: str, marketplaces: tuple[str, ...], as_json: bool) -> None:
    """Find catalog items by an identifier such as an EAN (Catalog Items searchCatalogItems), one search per marketplace.

    Every page of each answer is read. A SKU search sends [amazon] seller_id, which it needs.
    Exit 0 when an item is found, 1 when none is, 2 on an error.
    """

    def work(settings: AmazonSettings, transport: SpApiTransport) -> tuple[CatalogMatch, ...]:
        wanted = SearchCatalogItemsIdentifiersType(identifier_type)
        seller = seller_id(settings, needed_by="catalog-search --type SKU") if wanted is SearchCatalogItemsIdentifiersType.SKU else None
        return catalog_search(
            transport,
            identifier=identifier,
            identifier_type=wanted,
            marketplace_ids=marketplace_ids(settings, given=marketplaces),
            seller_id=seller,
        )

    matches = _guarded(ctx, as_json=as_json, work=work)

    def human() -> None:
        if not matches:
            click.echo(_shown(f"no catalog item with {identifier_type} {identifier}"))
        for match in matches:
            click.echo(_shown(f"{match.marketplace_id}  {match.asin or '-'}  {match.item_name or ''}".rstrip()))

    _finish(ctx, _Outcome(data=[asdict(match) for match in matches], answer_is_yes=bool(matches), human=human), as_json=as_json)
