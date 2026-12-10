"""The committed Catalog Items package: identical to what the generator writes, and able to read
every answer the model's own sandbox examples carry."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from generate import GENERATED_FILES, generate_file

from lib_amazon_api.apis.catalog_items_2022_04_01 import models

ROOT = Path(__file__).resolve().parent.parent
CATALOG = "catalog-items-api-model/catalogItems_2022-04-01.json"
PACKAGE_DIR = ROOT / "src" / "lib_amazon_api" / "apis" / "catalog_items_2022_04_01"
_NO_SANDBOX: dict[str, Any] = {"static": []}


def _sandbox_cases() -> list[tuple[str, str, dict[str, Any]]]:
    document: dict[str, Any] = json.loads((ROOT / "spec" / "models" / CATALOG).read_text(encoding="utf-8"))
    cases: list[tuple[str, str, dict[str, Any]]] = []
    for item in document["paths"].values():
        for operation in item.values():
            for status, response in operation["responses"].items():
                sandbox: dict[str, Any] = response.get("x-amzn-api-sandbox") or _NO_SANDBOX
                cases.extend((operation["operationId"], status, entry["response"]) for entry in sandbox["static"])
    return cases


@pytest.mark.os_agnostic
def test_the_catalog_is_in_the_generated_set() -> None:
    assert CATALOG in GENERATED_FILES


@pytest.mark.os_agnostic
def test_regenerating_the_catalog_gives_the_committed_files() -> None:
    commit = (ROOT / "spec" / "PINNED").read_text(encoding="utf-8").strip()

    package = generate_file(ROOT / "spec" / "models", CATALOG, commit=commit)

    assert package.package == PACKAGE_DIR.name
    for name, text in package.modules.items():
        assert (PACKAGE_DIR / name).read_text(encoding="utf-8") == text, f"{name} drifted: run python scripts/generate_apis.py"
    assert sorted(path.name for path in PACKAGE_DIR.glob("*.py")) == sorted(package.modules)


@pytest.mark.os_agnostic
def test_the_model_carries_sandbox_examples_for_both_operations() -> None:
    cases = _sandbox_cases()

    assert sorted({(operation, status) for operation, status, _ in cases}) == [
        ("getCatalogItem", "200"),
        ("getCatalogItem", "400"),
        ("searchCatalogItems", "200"),
        ("searchCatalogItems", "400"),
    ]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("operation", "status", "body"), _sandbox_cases(), ids=lambda value: value if isinstance(value, str) else "body")
def test_every_sandbox_answer_decodes_and_dumps_back_unchanged(operation: str, status: str, body: dict[str, Any]) -> None:
    model: Any = models.ErrorList if status != "200" else (models.Item if operation == "getCatalogItem" else models.ItemSearchResults)

    decoded = model.model_validate(body)

    assert decoded.model_dump(mode="json", exclude_none=True) == body
