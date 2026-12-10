"""Generate the client package of one model file, and the command line around it.

``generate_file`` reads one Swagger 2.0 model file and returns the three module texts of its
package (``__init__.py``, ``models.py``, ``client.py``), already formatted by ruff, plus a
report: counts, operations on the default rate, operations with only half a pagination pair.
``main`` writes the packages of :data:`GENERATED_FILES` (or of the files named on the command
line), or with ``--check`` only compares them with what is on disk.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .jsonutil import JsonMap, UnhandledConstructError, as_map, get_map, get_str
from .naming import package_name, pascal_case
from .operations import OperationsResult, convert_operations
from .render_client import ClientModule, render_client
from .render_models import ModelsModule, model_refs, render_models
from .schema import SchemaConverter

if TYPE_CHECKING:
    from .ir import ModelDecl, TypeExpr

__all__ = [
    "GENERATED_FILES",
    "GeneratedPackage",
    "GenerationReport",
    "format_source",
    "generate_file",
    "main",
]

#: Model files the repository carries generated packages for, relative to ``spec/models``.
GENERATED_FILES = ("catalog-items-api-model/catalogItems_2022-04-01.json",)

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SWAGGER_VERSION = "2.0"


@dataclass(slots=True)
class GenerationReport:
    """What one file produced and what deserves a look.

    Attributes:
        file: The model file.
        package: The generated package name.
        definitions: Definitions in the file.
        models: Model classes written (inline ones included).
        enums: Enum classes written.
        aliases: Aliases written.
        operations: Operations in the file.
        methods: Operation methods written.
        page_methods: Pagination methods written.
        default_rate: Operations that got the default rate.
        override_rate: Operations whose rate row came from the override table.
        half_pagination: Operations with only one side of a pagination pair.
    """

    file: str
    package: str
    definitions: int = 0
    models: int = 0
    enums: int = 0
    aliases: int = 0
    operations: int = 0
    methods: int = 0
    page_methods: int = 0
    default_rate: list[str] = field(default_factory=list[str])
    override_rate: list[str] = field(default_factory=list[str])
    half_pagination: list[str] = field(default_factory=list[str])

    def lines(self) -> list[str]:
        """Return the report as text lines."""
        lines = [
            f"{self.file} -> {self.package}: {self.definitions} definitions, {self.models} models, {self.enums} enums, "
            f"{self.aliases} aliases, {self.operations} operations, {self.methods} methods, {self.page_methods} page methods",
        ]
        lines += [f"  default rate: {name}" for name in self.default_rate]
        lines += [f"  override rate: {name}" for name in self.override_rate]
        lines += [f"  half pagination: {note}" for note in self.half_pagination]
        return lines


@dataclass(frozen=True, slots=True)
class GeneratedPackage:
    """The formatted module texts of one package and its report.

    Attributes:
        package: The package name under ``lib_amazon_api.apis``.
        modules: File name to source text.
        report: The report.
    """

    package: str
    modules: dict[str, str]
    report: GenerationReport


def format_source(source: str) -> str:
    """Return ``source`` with its imports sorted and formatted by the project's ruff settings.

    ruff runs from the project root on standard input, with a fixed file name inside the
    package so it applies the package's settings (first-party imports). The argument lists are
    literal on purpose: the source travels on stdin, never on the command line.

    Args:
        source: Python source.

    Returns:
        The formatted source.

    Raises:
        RuntimeError: ruff refused the source (it does not parse).
    """
    fixed = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--select",
            "I,RUF022",
            "--fix",
            "--exit-zero",
            "--quiet",
            "--stdin-filename",
            "src/lib_amazon_api/apis/generated.py",
            "-",
        ],
        input=source.encode("utf-8"),
        capture_output=True,
        cwd=_PROJECT_ROOT,
        check=False,
    )
    if fixed.returncode != 0:
        raise RuntimeError(f"ruff check failed: {fixed.stderr.decode('utf-8', 'replace')}")
    formatted = subprocess.run(
        [sys.executable, "-m", "ruff", "format", "--quiet", "--stdin-filename", "src/lib_amazon_api/apis/generated.py", "-"],
        input=fixed.stdout,
        capture_output=True,
        cwd=_PROJECT_ROOT,
        check=False,
    )
    if formatted.returncode != 0:
        raise RuntimeError(f"ruff format failed: {formatted.stderr.decode('utf-8', 'replace')}")
    return formatted.stdout.decode("utf-8")


def _closure(roots: list[TypeExpr], models: dict[str, ModelDecl]) -> set[str]:
    reached: set[str] = set()
    pending = [name for root in roots for name in model_refs(root)]
    while pending:
        name = pending.pop()
        if name in reached:
            continue
        reached.add(name)
        pending.extend(ref for item in models[name].fields for ref in model_refs(item.type))
    return reached


def _load(path: Path) -> JsonMap:
    where = path.name
    document = as_map(json.loads(path.read_text(encoding="utf-8")), where)
    if document.get("swagger") != _SWAGGER_VERSION:
        raise UnhandledConstructError(where, "not a Swagger 2.0 document")
    return document


def _header(relative: str, commit: str) -> str:
    return f"# @generated by scripts/generate_apis.py; do not edit by hand.\n# Source: spec/models/{relative} at spec commit {commit}."


def _info(document: JsonMap, where: str) -> tuple[str, str, str]:
    info = get_map(document, "info", where)
    description = info.get("description")
    return get_str(info, "title", f"{where}/info"), get_str(info, "version", f"{where}/info"), description if isinstance(description, str) else ""


def _report(relative: str, package: str, converter: SchemaConverter, result: OperationsResult, document: JsonMap) -> GenerationReport:
    report = GenerationReport(file=relative, package=package)
    report.definitions = len(get_map(document, "definitions", relative)) if "definitions" in document else 0
    report.models, report.enums, report.aliases = len(converter.models), len(converter.enums), len(converter.aliases)
    report.operations = report.methods = len(result.operations)
    report.page_methods = sum(1 for op in result.operations if op.pagination is not None)
    report.default_rate = [op.operation_id for op in result.operations if op.rate.source == "default"]
    report.override_rate = [op.operation_id for op in result.operations if op.rate.source == "override" or op.rate.application_rate is not None]
    report.half_pagination = list(result.half_pagination)
    return report


def generate_file(spec_models: Path, relative: str, *, commit: str) -> GeneratedPackage:
    """Generate the package of one model file.

    Args:
        spec_models: The ``spec/models`` directory.
        relative: The model file, relative to ``spec_models`` (forward slashes).
        commit: The spec commit, written into the ``@generated`` header.

    Returns:
        The formatted modules and the report.

    Raises:
        UnhandledConstructError: The file holds a construct the generator does not handle.
    """
    path = spec_models / relative
    document = _load(path)
    title, version, description = _info(document, path.name)
    package = package_name(path.stem, version)
    converter = SchemaConverter(document, where=path.name)
    converter.convert_definitions()
    result = convert_operations(document, converter, file_name=path.name)
    request_only = _closure(result.request_roots, converter.models) - _closure(result.response_roots, converter.models)
    header = _header(relative, commit)
    models = ModelsModule(
        header=header,
        doc=f"Models of the {title}, version {version}.",
        enums=list(converter.enums.values()),
        models=list(converter.models.values()),
        aliases=list(converter.aliases.values()),
        request_only=frozenset(request_only),
    )
    class_name = pascal_case(package.rsplit("_", version.count("-") + 1)[0]) + "Client"
    client_doc = f"Client of the {title}, version {version}.\n\n{description.strip()}".strip()
    client = ClientModule(header=header, doc=client_doc, api=package, class_name=class_name, operations=tuple(result.operations))
    init = f'{header}\n"""{title}, version {version}: the client and its models."""\n\nfrom .client import {class_name}\n\n__all__ = ["{class_name}"]\n'
    modules = {"__init__.py": format_source(init), "models.py": format_source(render_models(models)), "client.py": format_source(render_client(client))}
    return GeneratedPackage(package=package, modules=modules, report=_report(relative, package, converter, result, document))


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate the SP-API client packages from the vendored models.")
    parser.add_argument("files", nargs="*", help="model files relative to spec/models (default: the generated set)")
    parser.add_argument("--check", action="store_true", help="compare with the files on disk; write nothing")
    parser.add_argument("--root", type=Path, default=_PROJECT_ROOT, help="the project root")
    return parser.parse_args(argv)


def _apply(package: GeneratedPackage, target: Path, *, check: bool) -> list[str]:
    drifted: list[str] = []
    for name, text in package.modules.items():
        path = target / package.package / name
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            continue
        drifted.append(str(path.relative_to(target.parents[2])))
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
    return drifted


def main(argv: list[str] | None = None) -> int:
    """Generate (or check) the client packages.

    Args:
        argv: Arguments without the program name; ``sys.argv[1:]`` when None.

    Returns:
        0 when everything was written (or, with ``--check``, nothing drifted); 1 when ``--check``
        found drift; 2 when the generator refused a construct.
    """
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    root: Path = args.root
    commit = (root / "spec" / "PINNED").read_text(encoding="utf-8").strip()
    target = root / "src" / "lib_amazon_api" / "apis"
    drifted: list[str] = []
    for relative in args.files or GENERATED_FILES:
        try:
            package = generate_file(root / "spec" / "models", relative, commit=commit)
        except UnhandledConstructError as exc:
            sys.stderr.write(f"refused: {exc}\n")
            return 2
        sys.stdout.write("\n".join(package.report.lines()) + "\n")
        drifted += _apply(package, target, check=args.check)
    for path in drifted:
        sys.stdout.write(f"{'drifted' if args.check else 'wrote'}: {path}\n")
    return 1 if args.check and drifted else 0
