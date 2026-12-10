"""The committed generated packages: no drift from the generator, nothing stale, imported lazily."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from generate import GENERATED_FILES, main

ROOT = Path(__file__).resolve().parent.parent
APIS = ROOT / "src" / "lib_amazon_api" / "apis"
_SOURCE_LINE = "# Read from spec/models/"


@pytest.mark.os_agnostic
def test_regenerating_every_model_file_changes_nothing_on_disk(capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["--check"])

    out = capsys.readouterr().out
    assert [line for line in out.splitlines() if line.startswith("drifted:")] == []
    assert rc == 0
    assert "total: 394 operations, 394 methods, 41 default rate" in out


@pytest.mark.os_agnostic
def test_every_generated_package_comes_from_one_model_file_of_the_set() -> None:
    packages = sorted(path for path in APIS.iterdir() if path.is_dir() and not path.name.startswith("_"))
    sources: list[str] = []
    for package in packages:
        header = (package / "__init__.py").read_text(encoding="utf-8").splitlines()
        sources.extend(line.removeprefix(_SOURCE_LINE) for line in header[:3] if line.startswith(_SOURCE_LINE))
        assert sorted(path.name for path in package.glob("*.py")) == ["__init__.py", "client.py", "models.py"], package.name

    assert sorted(sources) == sorted(GENERATED_FILES)
    assert len(packages) == 73


@pytest.mark.os_agnostic
def test_importing_the_library_imports_no_generated_package() -> None:
    """A fresh interpreter (tests/lazy_import_probe.py): the root package and ``apis`` load none of the 73."""
    done = subprocess.run(
        [sys.executable, "-m", "lazy_import_probe"],
        cwd=Path(__file__).parent,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    before, name, after = done.stdout.splitlines()
    assert before == ""
    assert name == "OrdersClient"
    assert after.split(",") == ["lib_amazon_api.apis.orders_v0", "lib_amazon_api.apis.orders_v0.client", "lib_amazon_api.apis.orders_v0.models"]
