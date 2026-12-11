"""CLI stories: every invocation a single beat."""

from __future__ import annotations

from typing import TYPE_CHECKING, NoReturn

import lib_cli_exit_tools
import pytest
import rich_click as click

from lib_amazon_api import __init__conf__
from lib_amazon_api import cli as cli_mod

if TYPE_CHECKING:
    from click.testing import CliRunner, Result


def _broken_settings() -> NoReturn:
    # An error no command handles, so it reaches lib_cli_exit_tools, which renders it.
    raise RuntimeError("the settings source broke")


def _exiting_settings() -> NoReturn:
    raise SystemExit(42)


#: The SP-API commands read their settings through this environment and fail unhandled.
BROKEN = cli_mod.CliEnvironment(settings=_broken_settings)


@pytest.mark.os_agnostic
def test_when_cli_runs_without_arguments_help_is_printed(cli_runner: CliRunner) -> None:
    """When CLI runs without arguments, help should be displayed."""
    result = cli_runner.invoke(cli_mod.cli, [])

    assert result.exit_code == 0
    assert "Usage:" in result.output


@pytest.mark.os_agnostic
@pytest.mark.parametrize("flag", ["--traceback", "--no-traceback"])
def test_a_traceback_flag_without_a_command_prints_help(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    """An explicit traceback flag with no command prints help like a bare call, exit 0."""
    exit_code = cli_mod.main([flag])

    assert exit_code == 0
    assert "Usage:" in capsys.readouterr().out


@pytest.mark.os_agnostic
def test_default_shows_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    """By default (no flags), full traceback should appear on errors."""
    exit_code = cli_mod.main(["health"], environment=BROKEN)

    assert exit_code != 0

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "Traceback" in output


@pytest.mark.os_agnostic
def test_no_traceback_flag_suppresses_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    """When --no-traceback is used, only simple error message should appear."""
    exit_code = cli_mod.main(["--no-traceback", "health"], environment=BROKEN)

    assert exit_code != 0

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "RuntimeError: the settings source broke" in output
    assert "Traceback" not in output


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("flags", "shows_traceback"),
    [(("--no-traceback", "--traceback"), True), (("--traceback", "--no-traceback"), False)],
)
def test_the_last_traceback_flag_decides_as_click_parses_it(
    flags: tuple[str, ...],
    shows_traceback: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Of --traceback and --no-traceback the last one wins, as click parses it."""
    exit_code = cli_mod.main([*flags, "health"], environment=BROKEN)

    assert exit_code != 0
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert ("Traceback" in output) is shows_traceback
    assert "the settings source broke" in output


@pytest.mark.os_agnostic
def test_an_option_value_spelled_no_traceback_keeps_the_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    """A '--no-traceback' token click reads as an option's value does not turn tracebacks off."""
    exit_code = cli_mod.main(["catalog-search", "--identifier", "--no-traceback"], environment=BROKEN)

    assert exit_code != 0
    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert "the settings source broke" in output
    assert "Traceback" in output


@pytest.mark.os_agnostic
def test_when_info_is_invoked_the_metadata_is_displayed(cli_runner: CliRunner) -> None:
    """Info command should display package metadata."""
    result: Result = cli_runner.invoke(cli_mod.cli, ["info"])

    assert result.exit_code == 0
    assert f"Info for {__init__conf__.name}:" in result.output
    assert __init__conf__.version in result.output


@pytest.mark.os_agnostic
def test_when_an_unknown_command_is_used_a_helpful_error_appears(cli_runner: CliRunner) -> None:
    """Unknown commands should produce a helpful error message."""
    result: Result = cli_runner.invoke(cli_mod.cli, ["does-not-exist"])

    assert result.exit_code != 0
    assert "No such command" in result.output


@pytest.mark.os_agnostic
def test_main_returns_zero_on_success() -> None:
    """Main should return 0 for successful commands."""
    exit_code = cli_mod.main(["info"])
    assert exit_code == 0


@pytest.mark.os_agnostic
def test_main_returns_nonzero_on_failure(capsys: pytest.CaptureFixture[str]) -> None:
    """Main returns the exit code of the failure the command met: here the injected settings source's.

    The real settings fail too on a machine without SP-API credentials, but with a handled
    ConfigurationError (exit 2) and another message, so only the injected failure passes.
    """
    exit_code = cli_mod.main(["--no-traceback", "health"], environment=BROKEN)

    assert exit_code == lib_cli_exit_tools.get_system_exit_code(RuntimeError("the settings source broke"))
    assert exit_code != 0
    captured = capsys.readouterr()
    assert "RuntimeError: the settings source broke" in captured.out + captured.err


@pytest.mark.os_agnostic
def test_version_option_displays_version(cli_runner: CliRunner) -> None:
    """--version should display the package version."""
    result = cli_runner.invoke(cli_mod.cli, ["--version"])

    assert result.exit_code == 0
    assert __init__conf__.version in result.output
    assert __init__conf__.shell_command in result.output


@pytest.mark.os_agnostic
def test_main_translates_system_exit_into_its_exit_code() -> None:
    """A SystemExit escaping a command should surface as that exit code."""
    assert cli_mod.main(["health"], environment=cli_mod.CliEnvironment(settings=_exiting_settings)) == 42


@pytest.mark.os_agnostic
def test_main_reports_the_code_a_command_passed_to_ctx_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A command that ends normally still reports its own ``ctx.exit()`` code.

    Click runs with ``standalone_mode=False``, so ``ctx.exit(n)`` is *returned*
    rather than raised. Dropping that value would collapse "ran fine, the
    answer is no" into success, which is what lib_cli_exit_tools 2.3.4 fixed.
    """

    @click.command("nothing-found")
    @click.pass_context
    def nothing_found(ctx: click.Context) -> None:
        ctx.exit(3)

    monkeypatch.setattr(cli_mod, "cli", nothing_found)

    assert cli_mod.main([]) == 3


@pytest.mark.os_agnostic
def test_help_option_displays_help(cli_runner: CliRunner) -> None:
    """--help should display usage information."""
    result = cli_runner.invoke(cli_mod.cli, ["--help"])

    assert result.exit_code == 0
    assert "Usage:" in result.output
    assert "--traceback" in result.output
