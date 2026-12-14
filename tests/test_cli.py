"""CLI stories: every invocation a single beat."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import lib_cli_exit_tools
import pytest
import rich_click as click
from sp_api_fakes import FakeClock, Recorded, Reply, local_overrides, make_settings, running_server

from lib_amazon_api import __init__conf__
from lib_amazon_api import cli as cli_mod
from lib_amazon_api.cli import sp_api
from lib_amazon_api.composition import create_transport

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
def test_main_reports_the_code_a_command_passed_to_ctx_exit(capsys: pytest.CaptureFixture[str]) -> None:
    """A command that ends normally still reports its own ``ctx.exit()`` code.

    Click runs with ``standalone_mode=False``, so ``ctx.exit(n)`` is *returned*
    rather than raised. Dropping that value would collapse "ran fine, the
    answer is no" into success, which is what lib_cli_exit_tools 2.3.4 fixed.
    The real ``health`` command answers no here: no marketplace participates.
    """
    participations = {"payload": [{"marketplace": {"id": "A13V1IB3VIYZZH", "countryCode": "FR"}, "participation": {"isParticipating": False}}]}

    def answer(request: Recorded) -> Reply:
        if request.path == "/auth/o2/token":
            return Reply(body=b'{"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}')
        return Reply(body=json.dumps(participations).encode())

    with running_server(answer) as sp:
        settings = make_settings()
        environment = cli_mod.CliEnvironment(
            settings=lambda: settings, transports=lambda chosen: sp.owns(create_transport(chosen, overrides=local_overrides(sp, sp, FakeClock())))
        )

        assert cli_mod.main(["health"], environment=environment) == cli_mod.EXIT_NO
    assert capsys.readouterr().out == "A13V1IB3VIYZZH  FR  -  not participating\n"


@pytest.mark.os_agnostic
def test_help_option_displays_help(cli_runner: CliRunner) -> None:
    """--help should display usage information."""
    result = cli_runner.invoke(cli_mod.cli, ["--help"])

    assert result.exit_code == 0
    assert "Usage:" in result.output
    assert "--traceback" in result.output


@pytest.mark.os_agnostic
def test_the_traceback_option_help_says_it_covers_unexpected_errors_only() -> None:
    option = next(param for param in cli_mod.cli.params if param.name == "traceback")

    assert isinstance(option, click.Option)
    assert option.help is not None
    assert "traceback on unexpected errors" in option.help
    assert "a failed SP-API call or a configuration error prints one line" in option.help


SP_API_COMMANDS = {"health": sp_api.cli_health, "call": sp_api.cli_call, "asin-for-sku": sp_api.cli_asin_for_sku, "catalog-search": sp_api.cli_catalog_search}


def _first_paragraph(text: str | None) -> str:
    return inspect.cleandoc(text or "").split("\n\n")[0].replace("\n", " ").strip()


@pytest.mark.os_agnostic
def test_the_root_group_lists_each_sp_api_command_with_the_first_paragraph_of_its_own_help() -> None:
    """The stand-ins carry the line the root help shows; it must not drift from the real command's help."""
    listed = {name: _first_paragraph(cli_mod.cli.commands[name].help) for name in SP_API_COMMANDS}

    assert listed == {name: _first_paragraph(command.help) for name, command in SP_API_COMMANDS.items()}
    assert sorted(cli_mod.cli.commands) == sorted([*SP_API_COMMANDS, "info"])
    assert sorted(sp_api.__all__) == sorted(command.callback.__name__ for command in SP_API_COMMANDS.values() if command.callback is not None)


def _probe(*args: str) -> tuple[int, str, list[str]]:
    """Run tests/cli_startup_probe.py in a fresh interpreter; return its exit code, stdout and the heavy modules it loaded."""
    src = Path(__file__).resolve().parents[1] / "src"
    done = subprocess.run(
        [sys.executable, "-m", "cli_startup_probe"],
        cwd=Path(__file__).parent,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(src), os.environ.get("PYTHONPATH", "")]),
            "COLUMNS": "200",
            "CLI_STARTUP_PROBE_ARGS": json.dumps(list(args)),
        },
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )
    *_, library, loaded = done.stderr.splitlines()
    # The child imported the tree under test, not whatever copy the venv's install points at.
    assert Path(library).resolve().is_relative_to(src.resolve())
    return done.returncode, done.stdout, loaded.split(",") if loaded else []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("args", [["--version"], ["info"], ["--help"], []], ids=["version", "info", "help", "bare"])
def test_version_info_and_help_load_no_sp_api_code(args: list[str]) -> None:
    """A fresh interpreter: these command lines import neither the SP-API commands nor what they need."""
    code, output, loaded = _probe(*args)

    assert code == 0
    assert output
    assert loaded == []


@pytest.mark.os_agnostic
def test_an_sp_api_command_loads_its_module_when_it_runs() -> None:
    """The positive control: showing an SP-API command's own help imports its module and what it needs."""
    code, output, loaded = _probe("health", "--help")

    assert code == 0
    assert "--json" in output
    assert {"lib_amazon_api.cli.sp_api", "lib_amazon_api.composition", "lib_amazon_api.config", "lib_amazon_api.commands"} <= set(loaded)


_JAPANESE = "".join(map(chr, (0x65E5, 0x672C, 0x306E, 0x5546, 0x54C1)))
_ITEM_NAME = _JAPANESE + chr(0x1F600)
_SEARCH = ["--no-traceback", "catalog-search", "-i", "4006381333931"]


def _encoding_probe(*args: str) -> tuple[int, bytes, bytes]:
    """Run tests/cli_encoding_probe.py with stdout and stderr in cp1252, as Windows gives a redirected stream."""
    src = Path(__file__).resolve().parents[1] / "src"
    done = subprocess.run(
        [sys.executable, "-m", "cli_encoding_probe"],
        cwd=Path(__file__).parent,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(src), os.environ.get("PYTHONPATH", "")]),
            "PYTHONIOENCODING": "cp1252",
            "PYTHONUTF8": "0",
            "COLUMNS": "200",
            "CLI_ENCODING_PROBE_ARGS": json.dumps(list(args)),
        },
        capture_output=True,
        check=False,
        timeout=120,
    )
    return done.returncode, done.stdout, done.stderr


@pytest.mark.os_agnostic
def test_a_json_answer_holding_text_the_stdout_code_page_lacks_is_one_ascii_envelope() -> None:
    code, out, err = _encoding_probe(*_SEARCH, "--json")

    assert (code, err) == (cli_mod.EXIT_YES, b"")
    assert out.isascii()
    envelope = json.loads(out)
    assert envelope["ok"] is True
    assert _ITEM_NAME in json.dumps(envelope["data"], ensure_ascii=False)


@pytest.mark.os_agnostic
def test_a_human_answer_holding_text_the_stdout_code_page_lacks_is_printed_escaped() -> None:
    code, out, err = _encoding_probe(*_SEARCH)

    assert (code, err) == (cli_mod.EXIT_YES, b"")
    assert out.decode("cp1252").splitlines() == ["A1PA6795UKMFR9  B000TEST01  \\u65e5\\u672c\\u306e\\u5546\\u54c1\\U0001f600"]


@pytest.mark.os_agnostic
def test_a_usage_error_echoing_text_the_code_page_lacks_is_still_an_envelope_under_json() -> None:
    code, out, _ = _encoding_probe("--no-traceback", "call", "orders_v0", "getOrder", "--json", f"--nope-{_JAPANESE}")

    assert code == cli_mod.EXIT_ERROR
    envelope = json.loads(out)
    assert (envelope["ok"], envelope["error"]["type"]) == (False, "NoSuchOption")
    assert _JAPANESE in envelope["error"]["message"]


@pytest.mark.os_agnostic
def test_a_usage_error_echoing_text_the_code_page_lacks_reaches_stderr_without_json() -> None:
    code, out, err = _encoding_probe("--no-traceback", "call", "orders_v0", "getOrder", f"--nope-{_JAPANESE}")

    assert (code, out) == (cli_mod.EXIT_ERROR, b"")
    assert "--nope-\\u65e5" in err.decode("cp1252")
    assert "UnicodeEncodeError" not in err.decode("cp1252")
