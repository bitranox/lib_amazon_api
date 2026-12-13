"""Module entry stories ensuring `python -m` mirrors the CLI."""

from __future__ import annotations

import runpy
import sys

import pytest

from lib_amazon_api import cli as cli_mod


@pytest.mark.os_agnostic
def test_when_module_entry_returns_zero_the_story_matches_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Module entry should successfully execute the info command."""
    monkeypatch.setattr(sys, "argv", ["lib_amazon_api", "info"], raising=False)

    with pytest.raises(SystemExit) as exc:
        runpy.run_module("lib_amazon_api.__main__", run_name="__main__")

    assert exc.value.code == 0


@pytest.mark.os_agnostic
def test_when_module_entry_meets_a_usage_error_it_exits_with_two(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Module entry should report a usage error and exit with 2, as the console script does."""
    monkeypatch.setattr(sys, "argv", ["lib_amazon_api", "does-not-exist"], raising=False)

    with pytest.raises(SystemExit) as exc:
        runpy.run_module("lib_amazon_api.__main__", run_name="__main__")

    assert exc.value.code == 2
    assert "No such command" in capsys.readouterr().err


@pytest.mark.os_agnostic
def test_when_module_entry_imports_cli_the_alias_stays_intact() -> None:
    """CLI name should be accessible."""
    assert hasattr(cli_mod.cli, "name")
