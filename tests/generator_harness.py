"""Shared pieces of the generator tests: write a Swagger fixture, generate it, import the package.

The generated package is written into a temporary directory that is put on ``sys.path`` for the
lifetime of the import and removed again, with its modules, afterwards. The client talks to a
:class:`RecordingTransport`, a real implementation of the ``OperationTransport`` port, so no
generated code is patched.
"""

from __future__ import annotations

import contextlib
import copy
import importlib
import json
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from generate import generate_file
from generate.driver import format_sources
from generate.schemas_driver import SchemaSettings, build_schema_module

from lib_amazon_api.application.operations import OperationRequest, RawResponse

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path
    from types import ModuleType

__all__ = [
    "RecordingTransport",
    "answer",
    "imported_package",
    "imported_schema",
    "models_of",
    "variant",
    "write_fixture",
]

_COMMIT = "0" * 40


@dataclass
class RecordingTransport:
    """Answers each call with the next queued answer and keeps the requests."""

    answers: list[RawResponse]
    requests: list[OperationRequest] = field(default_factory=list[OperationRequest])

    def call(self, request: OperationRequest) -> RawResponse:
        """Record the request and return the next answer."""
        self.requests.append(request)
        return self.answers.pop(0)


def answer(status: int, body: object = None) -> RawResponse:
    """Return an answer with ``body`` as JSON, or an empty body when it is None."""
    return RawResponse(status=status, headers={}, body=b"" if body is None else json.dumps(body).encode())


def write_fixture(root: Path, relative: str, document: dict[str, Any]) -> Path:
    """Write ``document`` as ``<root>/models/<relative>`` and return the models directory."""
    spec_models = root / "models"
    path = spec_models / relative
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return spec_models


@contextlib.contextmanager
def imported_package(root: Path, relative: str, document: dict[str, Any]) -> Generator[ModuleType]:
    """Generate ``document``, import the package, and remove it from ``sys.modules`` afterwards."""
    package = generate_file(write_fixture(root, relative, document), relative, commit=_COMMIT)
    target = root / "out" / package.package
    target.mkdir(parents=True)
    for name, text in package.modules.items():
        (target / name).write_text(text, encoding="utf-8")
    sys.path.insert(0, str(root / "out"))
    try:
        yield importlib.import_module(package.package)
    finally:
        sys.path.remove(str(root / "out"))
        for name in [name for name in sys.modules if name.startswith(package.package)]:
            del sys.modules[name]


def variant(document: dict[str, Any], path: list[str | int], value: object) -> dict[str, Any]:
    """Return a deep copy of ``document`` with the node at ``path`` set to ``value``."""
    changed = copy.deepcopy(document)
    node: Any = changed
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return changed


def models_of(package: ModuleType) -> Any:
    """Return the ``models`` module of a generated package imported by :func:`imported_package`."""
    return sys.modules[f"{package.__name__}.models"]


@contextlib.contextmanager
def imported_schema(root: Path, document: dict[str, Any], *, request: bool = False, settings: SchemaSettings | None = None) -> Generator[ModuleType]:
    """Generate a JSON Schema fixture as ``feeds/fixture.json``, import its module, and remove it again afterwards.

    ``request`` makes the fixture a document the caller builds (request models); ``settings``
    replaces the per-file choices whole (``request`` is then ignored).
    """
    relative = "feeds/fixture.json"
    path = root / "schemas" / relative
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    chosen = settings if settings is not None else SchemaSettings(request_files=frozenset({relative}) if request else frozenset())
    built = build_schema_module(root / "schemas", relative, commit=_COMMIT, settings=chosen)
    text = format_sources({built.key: built.text}, package="schemas")[built.key]
    out = root / "out"
    out.mkdir()
    (out / "schema_fixture.py").write_text(text, encoding="utf-8")
    sys.path.insert(0, str(out))
    try:
        yield importlib.import_module("schema_fixture")
    finally:
        sys.path.remove(str(out))
        sys.modules.pop("schema_fixture", None)
