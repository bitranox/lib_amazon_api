"""The command line: ``info`` and the SP-API commands, on rich-click.

The SP-API commands (``health``, ``call``, ``asin-for-sku``, ``catalog-search``) live in
:mod:`lib_amazon_api.cli.sp_api`, which imports the generated clients, the transport and the
configuration. The root group holds a light stand-in for each of them that carries only its name
and the line the root help lists; the first time one of them runs, or shows its own help, the
stand-in imports that module and hands the rest of the command line to the real command. So
``--version``, ``--help`` and ``info`` load none of the SP-API code.

Each SP-API command takes ``--json``, which prints one envelope ``{"ok", "command", "data",
"skipped"}`` (plus ``"error"`` when ``ok`` is false) on stdout, also on failure, a usage error
included. ``skipped`` is always empty: these commands skip no check. The envelope is ASCII, every
other character a ``\\uXXXX`` escape. Warnings and human-readable errors go to stderr. Where stdout
or stderr cannot encode a character (a Windows code page on a redirected stream), human output
writes it as a backslash escape rather than failing.

Exit codes of the SP-API commands: 0 the answer is yes (the call worked, something was found),
1 the call worked and the answer is no (no marketplace, no listing, no catalog item), 2 an
error (bad input, configuration, or a failed call).

Contents:
    CLICK_CONTEXT_SETTINGS: Shared Click settings for consistent help.
    CliEnvironment: Where the settings and the transport come from (tests hand in their own).
    CliContext: The typed ``ctx.obj``.
    cli: Root command group with global options.
    cli_info: Print package metadata.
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

import codecs
import contextlib
import copy
import importlib
import sys
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import lib_cli_exit_tools
import rich_click as click

from .. import __init__conf__
from ..typed_click import option, version_option

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence

    from ..adapters.sp_api_transport import SpApiTransport
    from ..config import AmazonSettings

__all__ = [
    "CLICK_CONTEXT_SETTINGS",
    "EXIT_ERROR",
    "EXIT_NO",
    "EXIT_YES",
    "CliContext",
    "CliEnvironment",
    "cli",
    "cli_info",
    "main",
]

#: The call worked and the answer is yes.
EXIT_YES = 0
#: The call worked and the answer is no.
EXIT_NO = 1
#: Bad input, configuration, or a failed call.
EXIT_ERROR = 2

#: Shared Click context flags for consistent help output.
CLICK_CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"]}


@dataclass(frozen=True, slots=True)
class CliEnvironment:
    """Where the SP-API commands get their settings and their transport.

    Attributes:
        settings: Returns the ``[amazon]`` settings; None reads the layered configuration
            (:func:`lib_amazon_api.config.load_settings`).
        transports: Builds the transport from the settings; None builds it for Amazon's hosts
            (:func:`lib_amazon_api.composition.create_transport`).
    """

    settings: Callable[[], AmazonSettings] | None = None
    transports: Callable[[AmazonSettings], SpApiTransport] | None = None


@dataclass(slots=True)
class CliContext:
    """Typed context object for Click's ``ctx.obj``.

    Replaces an untyped dict so that every downstream command accesses
    strongly-typed attributes instead of string-keyed dictionary items.

    Attributes:
        traceback: Whether to show the full Python traceback on unexpected errors.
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
    help="Show the full Python traceback on unexpected errors (default: enabled); a failed SP-API call or a configuration error prints one line either way",
)
@click.pass_context
def cli(ctx: click.Context, *, traceback: bool) -> None:
    """Root command storing global flags.

    Records the ``--traceback/--no-traceback`` flag as click parsed it (the last one given wins)
    in the typed context object and in ``lib_cli_exit_tools.config``, which renders the error when
    a command fails. Invoked without a subcommand it prints help, with or without the flag.

    Args:
        ctx: Click context object for the command group.
        traceback: Whether to show the full Python traceback on unexpected errors, as click parsed it.

    Examples:
        >>> from click.testing import CliRunner
        >>> runner = CliRunner()
        >>> result = runner.invoke(cli, ["info"])
        >>> result.exit_code
        0
        >>> "Info for lib_amazon_api:" in result.output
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


@dataclass(frozen=True, slots=True)
class _Deferred:
    """One SP-API command as the root group knows it before its module is loaded."""

    attribute: str
    summary: str


#: Each SP-API command: the name of its object in :mod:`lib_amazon_api.cli.sp_api`, and the first
#: paragraph of its help, which the root help lists (a test keeps the two texts equal).
_SP_API_COMMANDS: MappingProxyType[str, _Deferred] = MappingProxyType(
    {
        "health": _Deferred("cli_health", "Check the credentials: list the marketplaces the seller takes part in (Sellers getMarketplaceParticipations)."),
        "call": _Deferred(
            "cli_call",
            "Call any operation: API is a package under lib_amazon_api.apis (orders_v0), OPERATION its id (getOrder) or method (get_order).",
        ),
        "asin-for-sku": _Deferred(
            "cli_asin_for_sku",
            "Print the ASIN of one of your SKUs in each marketplace (Listings Items getListingsItem; needs [amazon] seller_id).",
        ),
        "catalog-search": _Deferred(
            "cli_catalog_search",
            "Find catalog items by an identifier such as an EAN (Catalog Items searchCatalogItems), one search per marketplace.",
        ),
    }
)


def _sp_api_command(name: str) -> click.Command:
    """Import :mod:`lib_amazon_api.cli.sp_api` and return the command ``name``."""
    # A literal module name, never a computed one, so a compiler that bundles what a program
    # imports (Nuitka) finds the module.
    module = importlib.import_module("lib_amazon_api.cli.sp_api")
    command: object = getattr(module, _SP_API_COMMANDS[name].attribute)
    if not isinstance(command, click.Command):
        raise TypeError(f"lib_amazon_api.cli.sp_api.{_SP_API_COMMANDS[name].attribute} is not a click command")
    return command


class _DeferredCommand(click.RichCommand):
    """Stands in for an SP-API command until it runs; then the real command parses and runs.

    click builds a subcommand's context with ``make_context`` and then invokes
    ``context.command``, so returning the real command's context hands it everything: its
    options, its help, its usage errors and its callback.
    """

    def __init__(self, name: str) -> None:
        super().__init__(name=name, help=_SP_API_COMMANDS[name].summary, context_settings=CLICK_CONTEXT_SETTINGS, add_help_option=False)

    def make_context(self, info_name: str | None, args: list[str], parent: click.Context | None = None, **extra: Any) -> click.Context:
        """Return the real command's context for ``args``, importing its module first."""
        return _sp_api_command(self.name or "").make_context(info_name, args, parent=parent, **extra)


def _add_deferred_commands(group: click.Group) -> None:
    for name in _SP_API_COMMANDS:
        group.add_command(_DeferredCommand(name))


_add_deferred_commands(cli)


def _bound(environment: CliEnvironment | None) -> click.Group:
    """Return the root group itself, or a copy whose context starts with ``environment``."""
    if environment is None:
        return cli
    bound = copy.copy(cli)
    bound.context_settings = {**cli.context_settings, "obj": CliContext(environment=environment)}
    return bound


#: Encodings that can encode every character; a stream in any other one can meet text it lacks.
_UNICODE_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"})
#: Error handlers that raise on a character the encoding lacks (surrogateescape only spares lone surrogates).
_RAISING_ERRORS = frozenset({"strict", "surrogateescape"})


@runtime_checkable
class _TextStream(Protocol):
    """What :func:`_escaping_streams` reads and changes on a text stream."""

    @property
    def encoding(self) -> str: ...

    @property
    def errors(self) -> str | None: ...

    def reconfigure(self, *, errors: str | None = None) -> None: ...


def _reconfigurable(stream: object) -> _TextStream | None:
    """Return ``stream`` when it is a text stream whose error handler can change (an io.TextIOWrapper), else None."""
    return stream if isinstance(stream, _TextStream) else None


def _encodes_everything(encoding: str) -> bool:
    try:
        return codecs.lookup(encoding).name in _UNICODE_ENCODINGS
    except LookupError:
        return False


@contextlib.contextmanager
def _escaping_streams() -> Generator[None]:
    """While the command runs, let stdout and stderr write a character their encoding lacks as a backslash escape.

    On Windows a redirected or piped stream of Python 3.11 to 3.14 uses the ANSI code page
    (cp1252, say), so an item name in Japanese or a non-ASCII argument echoed in a usage error
    would raise UnicodeEncodeError in the middle of the output. Reconfiguring the streams covers
    every output path at once (human lines, the ``--json`` envelope, errors and warnings); the
    streams get their error handler back when the command ends.
    """
    changed: list[tuple[_TextStream, str | None]] = []
    for stream in filter(None, map(_reconfigurable, (sys.stdout, sys.stderr))):
        if stream.errors in _RAISING_ERRORS and not _encodes_everything(stream.encoding):
            changed.append((stream, stream.errors))
            stream.reconfigure(errors="backslashreplace")
    try:
        yield
    finally:
        for stream, errors in changed:
            stream.reconfigure(errors=errors)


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
        >>> main(["info"])  # doctest: +ELLIPSIS
        Info for lib_amazon_api:
        ...
        0

    """
    with _escaping_streams(), lib_cli_exit_tools.config_overrides(traceback=True, traceback_force_color=True):
        return lib_cli_exit_tools.run_cli(
            _bound(environment),
            argv=argv,
            prog_name=__init__conf__.shell_command,
        )
