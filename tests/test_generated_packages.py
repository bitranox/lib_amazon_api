"""The committed generated packages: no drift from the generator, nothing stale, imported lazily."""

from __future__ import annotations

import importlib
import inspect
import os
import re
import subprocess
import sys
from enum import Enum
from pathlib import Path

import pytest
from generate import GENERATED_FILES, main
from generate.driver import ProjectRuff

from lib_amazon_api.apis._runtime import Limits, RequestModel, ResponseModel
from lib_amazon_api.apis.data_kiosk_2023_11_15.models import CreateQuerySpecification
from lib_amazon_api.application.operations import OperationSpec
from lib_amazon_api.domain import RESTRICTED_OPERATIONS

ROOT = Path(__file__).resolve().parent.parent
APIS = ROOT / "src" / "lib_amazon_api" / "apis"
_CLIENT_CLASS = re.compile(r"^class (\w+Client):", re.MULTILINE)
_BUILDER = re.compile(r"RequestBuilder\((_[A-Z0-9_]+)\)")
_RESTRICTED = "Amazon lists this operation as restricted"


def _client_classes() -> dict[str, str]:
    """Map each generated package to the client class its client module defines."""
    return {path.parent.name: found[0] for path in sorted(APIS.glob("*/client.py")) if (found := _CLIENT_CLASS.findall(path.read_text(encoding="utf-8")))}


@pytest.mark.os_agnostic
def test_every_client_class_name_is_unique_and_names_its_version_when_the_api_has_several() -> None:
    classes = _client_classes()

    assert len(classes) == len(GENERATED_FILES)
    assert len(set(classes.values())) == len(classes)
    chosen = ("orders_v0", "orders_2026_01_01", "catalog_items_2022_04_01", "sellers_v1", "invoices_2024_06_19")
    assert {package: classes[package] for package in chosen} == {
        "orders_v0": "OrdersV0Client",
        "orders_2026_01_01": "Orders20260101Client",
        "catalog_items_2022_04_01": "CatalogItems20220401Client",
        "sellers_v1": "SellersClient",
        "invoices_2024_06_19": "InvoicesClient",
    }


@pytest.mark.os_agnostic
def test_every_required_field_list_names_fields_of_its_model_and_is_no_field_itself() -> None:
    checked = 0
    for package in sorted(_client_classes()):
        models = importlib.import_module(f"lib_amazon_api.apis.{package}.models")
        for value in vars(models).values():
            if isinstance(value, type) and issubclass(value, ResponseModel) and value is not ResponseModel:
                assert "required_in_requests__" not in value.model_fields, value.__name__
                assert value.required_in_requests__ <= set(value.model_fields), value.__name__
                checked += len(value.required_in_requests__)

    assert checked > 0


@pytest.mark.os_agnostic
def test_every_enum_field_table_maps_fields_of_its_model_to_enum_classes_and_is_no_field_itself() -> None:
    checked = 0
    open_models = 0
    for package in sorted(_client_classes()):
        models = importlib.import_module(f"lib_amazon_api.apis.{package}.models")
        for value in vars(models).values():
            if isinstance(value, type) and issubclass(value, ResponseModel) and value is not ResponseModel:
                assert {"enums_in_requests__", "extra_in_requests__"}.isdisjoint(value.model_fields), value.__name__
                assert set(value.enums_in_requests__) <= set(value.model_fields), value.__name__
                assert all(issubclass(enum, Enum) for enum in value.enums_in_requests__.values()), value.__name__
                checked += len(value.enums_in_requests__)
                open_models += value.extra_in_requests__

    assert checked > 0
    assert open_models > 0


@pytest.mark.os_agnostic
def test_every_limits_table_maps_fields_of_its_model_to_checked_limits_and_is_no_field_itself() -> None:
    counts = {"request-only": 0, "shared": 0}
    for package in sorted(_client_classes()):
        models = importlib.import_module(f"lib_amazon_api.apis.{package}.models")
        for value in vars(models).values():
            if not (isinstance(value, type) and issubclass(value, (RequestModel, ResponseModel)) and value not in (RequestModel, ResponseModel)):
                continue
            table = value.limits_in_requests__
            assert "limits_in_requests__" not in value.model_fields, value.__name__
            assert set(table) <= set(value.model_fields), value.__name__
            assert all(isinstance(limits, Limits) and limits != Limits() for limits in table.values()), value.__name__
            counts["request-only" if issubclass(value, RequestModel) else "shared"] += bool(table)

    assert counts["request-only"] > 0
    assert counts["shared"] > 0


_SOURCE_LINE = "# Read from spec/models/"


class _CountingRuff:
    """The project's ruff, recording each run and how many modules its tree held."""

    def __init__(self) -> None:
        self.runs: list[tuple[str, int]] = []
        self._ruff = ProjectRuff()

    def check(self, tree: Path) -> subprocess.CompletedProcess[bytes]:
        self.runs.append(("check", len(list(tree.rglob("*.py")))))
        return self._ruff.check(tree)

    def format(self, tree: Path) -> subprocess.CompletedProcess[bytes]:
        self.runs.append(("format", len(list(tree.rglob("*.py")))))
        return self._ruff.format(tree)


@pytest.mark.os_agnostic
def test_regenerating_every_model_file_changes_nothing_on_disk_and_formats_in_two_ruff_runs(capsys: pytest.CaptureFixture[str]) -> None:
    """Two ruff processes for all 219 modules; one pair per module (438) slowed every test running beside this one."""
    ruff = _CountingRuff()

    rc = main(["--check"], ruff=ruff)

    out = capsys.readouterr().out
    assert [line for line in out.splitlines() if line.startswith("drifted:")] == []
    assert rc == 0
    assert "total: 394 operations, 394 methods, 41 default rate" in out
    # 73 packages of three modules each, plus the two __init__.py files of the scratch layout.
    assert ruff.runs == [("check", 221), ("format", 221)]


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


def _operation_docs() -> dict[tuple[str, str], str]:
    """Map each generated operation (package, operation id) to its method's docstring, whitespace collapsed."""
    docs: dict[tuple[str, str], str] = {}
    for package, class_name in _client_classes().items():
        module = importlib.import_module(f"lib_amazon_api.apis.{package}.client")
        client: type = getattr(module, class_name)
        members: dict[str, object] = dict(vars(client))
        for name, method in members.items():
            if name.startswith(("_", "iter_")) or not inspect.isfunction(method):
                continue
            found = _BUILDER.search(inspect.getsource(method))
            assert found is not None, f"{package}.{name}"
            spec = getattr(module, found.group(1))
            assert isinstance(spec, OperationSpec)
            docs[(spec.api, spec.operation_id)] = " ".join((inspect.getdoc(method) or "").split())
    return docs


@pytest.mark.os_agnostic
def test_the_docstring_of_each_restricted_operation_and_no_other_says_how_its_restricted_data_token_is_sent() -> None:
    docs = _operation_docs()

    assert {key for key, doc in docs.items() if _RESTRICTED in doc} == {(row.key.api, row.key.operation_id) for row in RESTRICTED_OPERATIONS.values()}
    assert "Restricted Data Token for the data elements in [amazon.restricted_data] data_elements" in docs[("orders_v0", "getOrder")]
    assert "sends it with a Restricted Data Token, which the application's roles must allow" in docs[("orders_v0", "getOrderAddress")]
    assert "with [amazon.restricted_data] report_documents = true the transport sends it" in docs[("reports_2021_06_30", "getReportDocument")]


@pytest.mark.os_agnostic
def test_importing_the_library_imports_no_generated_package() -> None:
    """A fresh interpreter (tests/lazy_import_probe.py): the root package and ``apis`` load none of the 73."""
    # The child imports the tree under test, not whatever copy the venv's install points at.
    src = ROOT / "src"
    done = subprocess.run(
        [sys.executable, "-m", "lazy_import_probe"],
        cwd=Path(__file__).parent,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(src), os.environ.get("PYTHONPATH", "")])},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    library, before, name, after = done.stdout.splitlines()
    assert Path(library).resolve().is_relative_to(src.resolve())
    assert before == ""
    assert name == "OrdersV0Client"
    assert after.split(",") == ["lib_amazon_api.apis.orders_v0", "lib_amazon_api.apis.orders_v0.client", "lib_amazon_api.apis.orders_v0.models"]


@pytest.mark.os_agnostic
def test_a_data_kiosk_query_is_sent_as_the_graphql_text_it_is_given() -> None:
    text = 'query { analytics_salesAndTraffic_2023_11_15 { salesAndTrafficByDate(startDate: "2024-01-01") { date } } }'

    assert CreateQuerySpecification(query=text).model_dump(by_alias=True, exclude_none=True) == {"query": text}
