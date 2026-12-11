"""The command line: SP-API commands and the template's info, hello and fail, on rich-click.

The SP-API commands (``health``, ``call``, ``asin-for-sku``, ``catalog-search``) read the
``[amazon]`` settings, build a transport and hand the work to :mod:`lib_amazon_api.commands`;
this module only parses and renders. Each takes ``--json``, which prints one envelope
``{"ok", "command", "data", "skipped"}`` (plus ``"error"`` when ``ok`` is false) on stdout,
also on failure, a usage error included. ``skipped`` is always empty: these commands skip no
check. Warnings and human-readable errors go to stderr.

Exit codes of the SP-API commands: 0 the answer is yes (the call worked, something was found),
1 the call worked and the answer is no (no marketplace, no listing, no catalog item), 2 an
error (bad input, configuration, or a failed call).

Contents:
    CLICK_CONTEXT_SETTINGS: Shared Click settings for consistent help.
    CliEnvironment: Where the settings and the transport come from (tests hand in their own).
    cli: Root command group with global options.
    cli_info: Print package metadata.
    cli_hello: Demonstrate success path.
    cli_fail: Demonstrate error handling.
    cli_health, cli_call, cli_asin_for_sku, cli_catalog_search: The SP-API commands.
    main: Entry point for console scripts.

Note:
    The CLI is the primary adapter for local development workflows. Packaging
    targets register the console script defined in __init__conf__. The module
    entry point (python -m) reuses the same helpers for consistency.

    Process-level concerns - signal handling, exception rendering, and the
    exception-to-exit-code mapping - are delegated to ``lib_cli_exit_tools``
    rather than reimplemented here, so every bitranox CLI exits the same way.

"""

from __future__ import annotations

import copy
import json
import warnings
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, NoReturn, TypeVar

import lib_cli_exit_tools
import rich_click as click

from . import __init__conf__
from .apis.catalog_items_2022_04_01.models import SearchCatalogItemsIdentifiersType
from .behaviors import emit_greeting, raise_intentional_failure
from .commands import (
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
from .composition import create_transport
from .config import ConfigurationError, load_settings
from .domain.errors import AmazonApiError, ApiError, AuthenticationError, DocumentError
from .typed_click import argument, option, version_option

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from .adapters.sp_api_transport import SpApiTransport
    from .config import AmazonSettings

__all__ = [
    "CLICK_CONTEXT_SETTINGS",
    "EXIT_ERROR",
    "EXIT_NO",
    "EXIT_YES",
    "CliContext",
    "CliEnvironment",
    "cli",
    "cli_asin_for_sku",
    "cli_call",
    "cli_catalog_search",
    "cli_fail",
    "cli_health",
    "cli_hello",
    "cli_info",
    "main",
]

#: The call worked and the answer is yes.
EXIT_YES = 0
#: The call worked and the answer is no.
EXIT_NO = 1
#: Bad input, configuration, or a failed call.
EXIT_ERROR = 2
_IDENTIFIER_TYPES = [member.value for member in SearchCatalogItemsIdentifiersType]
_T = TypeVar("_T")

#: Shared Click context flags for consistent help output.
CLICK_CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"]}


def _production_transport(settings: AmazonSettings) -> SpApiTransport:
    return create_transport(settings)


@dataclass(frozen=True, slots=True)
class CliEnvironment:
    """Where the SP-API commands get their settings and their transport.

    Attributes:
        settings: Returns the ``[amazon]`` settings; by default the layered configuration.
        transports: Builds the transport from the settings; by default for Amazon's hosts.
    """

    settings: Callable[[], AmazonSettings] = load_settings
    transports: Callable[[AmazonSettings], SpApiTransport] = _production_transport


@dataclass(slots=True)
class CliContext:
    """Typed context object for Click's ``ctx.obj``.

    Replaces an untyped dict so that every downstream command accesses
    strongly-typed attributes instead of string-keyed dictionary items.

    Attributes:
        traceback: Whether to show full Python traceback on errors.
        environment: Where the SP-API commands get settings and transport.

    """

    traceback: bool = True
    environment: CliEnvironment = field(default_factory=CliEnvironment)


@click.group(
    help=__init__conf__.title,
    context_settings=CLICK_CONTEXT_SETTINGS,
    invoke_without_command=True,
)
@version_option(
    version=__init__conf__.version,
    prog_name=__init__conf__.shell_command,
    message=f"{__init__conf__.shell_command} version {__init__conf__.version}",
)
@option(
    "--traceback/--no-traceback",
    is_flag=True,
    default=True,
    help="Show full Python traceback on errors (default: enabled)",
)
@click.pass_context
def cli(ctx: click.Context, *, traceback: bool) -> None:
    """Root command storing global flags.

    Records the ``--traceback/--no-traceback`` flag as click parsed it (the last one given wins)
    in the typed context object and in ``lib_cli_exit_tools.config``, which renders the error when
    a command fails. Invoked without a subcommand it prints help, with or without the flag.

    Args:
        ctx: Click context object for the command group.
        traceback: Whether to show full Python traceback on errors, as click parsed it.

    Examples:
        >>> from click.testing import CliRunner
        >>> runner = CliRunner()
        >>> result = runner.invoke(cli, ["hello"])
        >>> result.exit_code
        0
        >>> "Hello World" in result.output
        True

    """
    ctx.ensure_object(CliContext)
    ctx.obj.traceback = traceback
    # click's parse decides, so an option value spelled "--no-traceback" is not a flag and
    # "--no-traceback --traceback" shows the traceback. main() restores the configuration after
    # the run; until this callback runs its default (traceback on) applies.
    lib_cli_exit_tools.config.traceback = traceback
    lib_cli_exit_tools.config.traceback_force_color = traceback

    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@cli.command("info", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_info() -> None:
    """Print resolved metadata so users can inspect installation details."""
    __init__conf__.print_info()


@cli.command("hello", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_hello() -> None:
    """Demonstrate the success path by emitting the canonical greeting."""
    emit_greeting()


@cli.command("fail", context_settings=CLICK_CONTEXT_SETTINGS)
def cli_fail() -> None:
    """Trigger the intentional failure helper to test error handling."""
    raise_intentional_failure()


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
        return json.dumps(envelope, ensure_ascii=False)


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
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        try:
            settings = environment.settings()
            with environment.transports(settings) as transport:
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
    help="A store by code (DE) or marketplace id of the configured region; repeat for several. Default: [amazon] marketplace_ids",
)


@cli.command("health", cls=_JsonCommand, context_settings=CLICK_CONTEXT_SETTINGS)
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


@cli.command("call", cls=_JsonCommand, context_settings=CLICK_CONTEXT_SETTINGS)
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


@cli.command("asin-for-sku", cls=_JsonCommand, context_settings=CLICK_CONTEXT_SETTINGS)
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
        return asins_for_sku(transport, seller_id=seller, sku=sku, marketplace_ids=marketplace_ids(settings, marketplaces))

    found = _guarded(ctx, as_json=as_json, work=work)
    listings = found or ()

    def human() -> None:
        if found is None:
            click.echo(_shown(f"no listing with SKU {sku}"))
        for listing in listings:
            click.echo(_shown(f"{listing.marketplace_id or '-'}  {listing.asin or '(no ASIN yet)'}  {listing.item_name or ''}".rstrip()))

    data = None if found is None else [asdict(listing) for listing in listings]
    _finish(ctx, _Outcome(data=data, answer_is_yes=any(listing.asin for listing in listings), human=human), as_json=as_json)


@cli.command("catalog-search", cls=_JsonCommand, context_settings=CLICK_CONTEXT_SETTINGS)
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
            marketplace_ids=marketplace_ids(settings, marketplaces),
            seller_id=seller,
        )

    matches = _guarded(ctx, as_json=as_json, work=work)

    def human() -> None:
        if not matches:
            click.echo(_shown(f"no catalog item with {identifier_type} {identifier}"))
        for match in matches:
            click.echo(_shown(f"{match.marketplace_id}  {match.asin or '-'}  {match.item_name or ''}".rstrip()))

    _finish(ctx, _Outcome(data=[asdict(match) for match in matches], answer_is_yes=bool(matches), human=human), as_json=as_json)


def _bound(environment: CliEnvironment | None) -> click.Group:
    """Return the root group itself, or a copy whose context starts with ``environment``."""
    if environment is None:
        return cli
    bound = copy.copy(cli)
    bound.context_settings = {**cli.context_settings, "obj": CliContext(environment=environment)}
    return bound


def main(argv: Sequence[str] | None = None, *, environment: CliEnvironment | None = None) -> int:
    """Execute the CLI and return the exit code.

    This is the entry point used by console scripts and python -m execution.
    Execution runs inside a ``lib_cli_exit_tools`` session, which installs
    signal handlers, renders any escaping exception to stderr, and translates
    it into the exit code the OS expects. A command that ends normally reports
    whatever it passed to ``ctx.exit()``, so "ran fine, answer is no" stays
    distinguishable from success.

    Tracebacks are on until the root group's callback records the
    ``--traceback/--no-traceback`` flag as click parsed it; the configuration
    is restored when the run ends.

    Args:
        argv: Optional sequence of CLI arguments. None uses sys.argv.
        environment: Where the SP-API commands get settings and transport; None for the
            layered configuration and Amazon's hosts.

    Returns:
        Exit code: 0 for success, non-zero for errors.

    Examples:
        >>> main(["hello"])
        Hello World
        0

    """
    with lib_cli_exit_tools.config_overrides(traceback=True, traceback_force_color=True):
        return lib_cli_exit_tools.run_cli(
            _bound(environment),
            argv=argv,
            prog_name=__init__conf__.shell_command,
        )
