"""Generate the client package of one model file, and the command line around it.

``build_file`` reads one Swagger 2.0 model file and returns the three module texts of its
package (``__init__.py``, ``models.py``, ``client.py``), not yet formatted, plus a report:
counts, operations on the default rate, operations with only half a pagination pair, limit
keywords written on a kind of value they do not apply to. Every pattern a request is checked
against must compile in the client's regex engine; a file with one that does not is refused.
``format_sources`` formats any number of module texts with one ``ruff check`` and one ``ruff
format`` run; ``generate_file`` is the two together for one file. ``main`` builds the packages
of :data:`GENERATED_FILES` (or of the files named on the command line), formats all of them in
one batch, and writes them, or with ``--check`` only compares them with what is on disk.

Formatting in one batch matters: two ruff processes per module meant 438 interpreter and 438
ruff starts for the whole set, enough load to slow every other test running beside the drift
test (a deadline test overran its bound on a Windows runner).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from lib_amazon_api.domain.operation_key import OperationKey
from lib_amazon_api.domain.restricted import restricted_operation

from .ir import ListOf, MapOf, ParamLocation, UnionOf
from .jsonutil import JsonMap, UnhandledConstructError, as_map, get_map, get_str
from .limits import check_model_patterns, check_pattern, patterns
from .naming import api_name, client_class_name, package_name
from .operations import OperationsResult, convert_operations
from .render_client import ClientModule, render_client
from .render_models import ModelsModule, model_refs, render_models
from .schema import DECIMAL, SchemaConverter
from .text import escape_docstring

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .ir import ModelDecl, OperationDecl, TypeExpr

__all__ = [
    "GENERATED_FILES",
    "REMOVED_STUBS",
    "GeneratedPackage",
    "GenerationReport",
    "ProjectRuff",
    "RuffRunner",
    "api_title",
    "build_file",
    "format_sources",
    "generate_file",
    "main",
    "pinned_commit",
    "write_or_check",
]

#: Model files the repository carries generated packages for, relative to ``spec/models``: every
#: Swagger file at the pinned commit. Kept as a literal so a model a sync adds or removes shows
#: up as a failing test instead of slipping in or out of the generated set.
GENERATED_FILES = (
    "action-items-api-model/actionItems_2026-06-01.json",
    "action-plans-api-model/actionPlans_2026-06-01.json",
    "amazon-warehousing-and-distribution-model/awd_2024-05-09.json",
    "aplus-content-api-model/aplusContent_2020-11-01.json",
    "application-integrations-api-model/appIntegrations-2024-04-01.json",
    "application-management-api-model/application_2023-11-30.json",
    "catalog-items-api-model/catalogItemsV0.json",
    "catalog-items-api-model/catalogItems_2020-12-01.json",
    "catalog-items-api-model/catalogItems_2022-04-01.json",
    "customer-feedback-api-model/customerFeedback_2024-06-01.json",
    "data-kiosk-api-model/dataKiosk_2023-11-15.json",
    "delivery-by-amazon/deliveryShipmentInvoiceV2022-07-01.json",
    "easy-ship-model/easyShip_2022-03-23.json",
    "external-fulfillment/externalFulfillmentInventory_2024-09-11.json",
    "external-fulfillment/externalFulfillmentLocation_2026-07-30.json",
    "external-fulfillment/externalFulfillmentReturns_2024-09-11.json",
    "external-fulfillment/externalFulfillmentShipments_2024-09-11.json",
    "fba-inbound-eligibility-api-model/fbaInbound.json",
    "fba-inventory-api-model/fbaInventory.json",
    "feeds-api-model/feeds_2021-06-30.json",
    "finance-remittance-api-model/financeRemittance-2026-03-17.json",
    "finances-api-model/financesInvoices_2026-06-25.json",
    "finances-api-model/financesV0.json",
    "finances-api-model/finances_2024-06-19.json",
    "finances-api-model/transfers_2024-06-01.json",
    "fulfillment-inbound-api-model/fulfillmentInboundV0.json",
    "fulfillment-inbound-api-model/fulfillmentInbound_2024-03-20.json",
    "fulfillment-outbound-api-model/fulfillmentOutbound_2020-07-01.json",
    "fulfillment-outbound-api-model/fulfillmentOutbound_2026-07-04.json",
    "invoices-api-model/InvoicesApiModel_2024-06-19.json",
    "listings-items-api-model/listingsItems_2020-09-01.json",
    "listings-items-api-model/listingsItems_2021-08-01.json",
    "listings-restrictions-api-model/listingsRestrictions_2021-08-01.json",
    "merchant-fulfillment-api-model/merchantFulfillmentV0.json",
    "messaging-api-model/messaging.json",
    "messaging-api-model/messaging_2026-04-20.json",
    "notifications-api-model/notifications.json",
    "orders-api-model/ordersV0.json",
    "orders-api-model/orders_2026-01-01.json",
    "product-fees-api-model/productFeesV0.json",
    "product-pricing-api-model/productPricingV0.json",
    "product-pricing-api-model/productPricing_2022-05-01.json",
    "product-type-definitions-api-model/definitionsProductTypes_2020-09-01.json",
    "promotions-api-model/promotions_2025-12-01.json",
    "replenishment-api-model/replenishment-2022-11-07.json",
    "reports-api-model/reports_2021-06-30.json",
    "sales-api-model/sales.json",
    "seller-wallet-api-model/sellerWallet_2024-03-01.json",
    "sellers-api-model/sellers.json",
    "services-api-model/services.json",
    "shipment-invoicing-api-model/shipmentInvoicingV0.json",
    "shipping-api-model/shipping.json",
    "shipping-api-model/shippingV2.json",
    "solicitations-api-model/solicitations.json",
    "supply-sources-api-model/supplySources_2020-07-01.json",
    "support-api-model/support_2025-02-01.json",
    "tokens-api-model/tokens_2021-03-01.json",
    "tracking-api-model/tracking_2026-01-30.json",
    "uploads-api-model/uploads_2020-11-01.json",
    "vehicles-api-model/vehicles_2024-11-01.json",
    "vendor-direct-fulfillment-inventory-api-model/vendorDirectFulfillmentInventoryV1.json",
    "vendor-direct-fulfillment-orders-api-model/vendorDirectFulfillmentOrdersV1.json",
    "vendor-direct-fulfillment-orders-api-model/vendorDirectFulfillmentOrders_2021-12-28.json",
    "vendor-direct-fulfillment-payments-api-model/vendorDirectFulfillmentPaymentsV1.json",
    "vendor-direct-fulfillment-sandbox-test-data-api-model/vendorDirectFulfillmentSandboxData_2021-10-28.json",
    "vendor-direct-fulfillment-shipping-api-model/vendorDirectFulfillmentShippingV1.json",
    "vendor-direct-fulfillment-shipping-api-model/vendorDirectFulfillmentShipping_2021-12-28.json",
    "vendor-direct-fulfillment-transactions-api-model/vendorDirectFulfillmentTransactionsV1.json",
    "vendor-direct-fulfillment-transactions-api-model/vendorDirectFulfillmentTransactions_2021-12-28.json",
    "vendor-invoices-api-model/vendorInvoices.json",
    "vendor-orders-api-model/vendorOrders.json",
    "vendor-shipments-api-model/vendorShipments.json",
    "vendor-transaction-status-api-model/vendorTransactionStatus.json",
)

#: The Markdown files under ``spec/models`` whose whole text says "This API has been removed";
#: they hold no model, so nothing is generated for them, and every run names them.
REMOVED_STUBS = (
    "authorization-api-model/authorization.md",
    "fba-small-and-light-api-model/fbaSmallandLight.md",
    "feeds-api-model/feeds_2020-09-04.md",
    "reports-api-model/reports_2020-09-04.md",
)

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
        token_alone: Operations whose model says the next-page token goes alone: their pager
            sends later pages with the token and the required parameters only.
        ignored_limits: Limit keywords written on a kind of value they do not apply to (left
            out of the checks and the docstrings).
        counted_limits: ``minLength``/``maxLength`` on arrays, read as item counts (checked and
            documented as such).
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
    token_alone: list[str] = field(default_factory=list[str])
    ignored_limits: list[str] = field(default_factory=list[str])
    counted_limits: list[str] = field(default_factory=list[str])

    def lines(self) -> list[str]:
        """Return the report as text lines."""
        lines = [
            f"{self.file} -> {self.package}: {self.definitions} definitions, {self.models} models, {self.enums} enums, "
            f"{self.aliases} aliases, {self.operations} operations, {self.methods} methods, {self.page_methods} page methods",
        ]
        lines += [f"  default rate: {name}" for name in self.default_rate]
        lines += [f"  override rate: {name}" for name in self.override_rate]
        lines += [f"  half pagination: {note}" for note in self.half_pagination]
        lines += [f"  token alone on later pages: {name}" for name in self.token_alone]
        lines += [f"  ignored limit: {note}" for note in self.ignored_limits]
        lines += [f"  limit read as an item count: {note}" for note in self.counted_limits]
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


class RuffRunner(Protocol):
    """Runs ruff over a scratch tree laid out like the project (the seam :func:`format_sources` takes)."""

    def check(self, tree: Path) -> subprocess.CompletedProcess[bytes]:
        """Sort the imports and ``__all__`` of every module under ``tree``, in place."""
        ...

    def format(self, tree: Path) -> subprocess.CompletedProcess[bytes]:
        """Format every module under ``tree``, in place."""
        ...


class ProjectRuff:
    """The ruff the project runs: this interpreter's, with the project's settings.

    The argument lists are literal on purpose: the tree is the working directory, so no path
    travels on the command line.
    """

    def check(self, tree: Path) -> subprocess.CompletedProcess[bytes]:
        """Sort the imports and ``__all__`` of every module under ``tree``, in place."""
        return subprocess.run(
            [sys.executable, "-m", "ruff", "check", "--select", "I,RUF022", "--fix", "--exit-zero", "--quiet", "."],
            capture_output=True,
            cwd=tree,
            check=False,
        )

    def format(self, tree: Path) -> subprocess.CompletedProcess[bytes]:
        """Format every module under ``tree``, in place."""
        return subprocess.run([sys.executable, "-m", "ruff", "format", "--quiet", "."], capture_output=True, cwd=tree, check=False)


def _check_ruff(done: subprocess.CompletedProcess[bytes], *, what: str) -> None:
    if done.returncode != 0:
        raise RuntimeError(f"ruff {what} failed: {done.stderr.decode('utf-8', 'replace')}")


def format_sources(sources: Mapping[str, str], *, ruff: RuffRunner | None = None, package: str = "apis") -> dict[str, str]:
    """Return every source with its imports sorted and formatted by the project's ruff settings.

    The sources are written into a temporary copy of the project's layout: the project's
    ``pyproject.toml`` at its root and each module where it belongs, under
    ``src/lib_amazon_api/<package>`` (with the two ``__init__.py`` files that make that path a
    package). ruff then runs once to sort the imports and once to format, over that whole tree,
    so it reads the project's settings and sorts ``lib_amazon_api`` as the file's own,
    first-party package, exactly as it would in the project itself.

    Args:
        sources: A relative POSIX path (``<package>/<module>.py``) to Python source.
        ruff: Runs ruff; :class:`ProjectRuff` when None.
        package: The subpackage of ``lib_amazon_api`` the sources belong in (``apis`` or ``schemas``).

    Returns:
        The same keys, the formatted sources.

    Raises:
        RuntimeError: ruff refused a source (it does not parse).
    """
    with tempfile.TemporaryDirectory(prefix="lib_amazon_api-generate-") as scratch:
        tree = Path(scratch)
        shutil.copyfile(_PROJECT_ROOT / "pyproject.toml", tree / "pyproject.toml")
        apis = tree / "src" / "lib_amazon_api" / package
        apis.mkdir(parents=True)
        (apis.parent / "__init__.py").write_text("", encoding="utf-8")
        (apis / "__init__.py").write_text("", encoding="utf-8")
        for key, text in sources.items():
            path = apis / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        runner = ProjectRuff() if ruff is None else ruff
        _check_ruff(runner.check(tree), what="check")
        _check_ruff(runner.format(tree), what="format")
        return {key: (apis / key).read_text(encoding="utf-8") for key in sources}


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
    # Two lines, so a long model path stays within the line length; worded so that neither line
    # parses as Python (ruff's commented-out-code check reads "Source: a/b.json" as code).
    return f"# @generated by scripts/generate_apis.py; do not edit by hand.\n# Read from spec/models/{relative}\n# at spec commit {commit}."


def api_title(raw: str) -> str:
    """Return a model's ``info.title`` as the generated docstrings name it.

    The docstrings put it after "the" and before ", version", so a leading "The " and a trailing
    period of Amazon's title would read twice or end a sentence early.

    Examples:
        >>> api_title("The Selling Partner API for Transfers.")
        'Selling Partner API for Transfers'
        >>> api_title("Selling Partner API for Tokens ")
        'Selling Partner API for Tokens'
        >>> api_title("Selling Partner API for Catalog Items")
        'Selling Partner API for Catalog Items'
    """
    return raw.strip().removeprefix("The ").removesuffix(".").strip()


def _info(document: JsonMap, where: str) -> tuple[str, str, str]:
    info = get_map(document, "info", where)
    description = info.get("description")
    title = api_title(get_str(info, "title", f"{where}/info"))
    return title, get_str(info, "version", f"{where}/info"), description if isinstance(description, str) else ""


def _report(relative: str, package: str, converter: SchemaConverter, result: OperationsResult, document: JsonMap) -> GenerationReport:
    report = GenerationReport(file=relative, package=package)
    report.definitions = len(get_map(document, "definitions", relative)) if "definitions" in document else 0
    report.models, report.enums, report.aliases = len(converter.models), len(converter.enums), len(converter.aliases)
    report.operations = report.methods = len(result.operations)
    report.page_methods = sum(1 for op in result.operations if op.pagination is not None)
    report.default_rate = [op.operation_id for op in result.operations if op.rate.source == "default"]
    report.override_rate = [op.operation_id for op in result.operations if op.rate.source == "override" or op.rate.application_rate is not None]
    report.half_pagination = list(result.half_pagination)
    report.token_alone = [op.operation_id for op in result.operations if op.pagination is not None and op.pagination.token_alone]
    report.ignored_limits = converter.ignored_limits
    report.counted_limits = converter.counted_limits
    return report


def _check_request_patterns(models: dict[str, ModelDecl], request_side: set[str], operations: list[OperationDecl], file_name: str) -> None:
    """Refuse a pattern a request is checked against that the client's regex engine cannot compile."""
    check_model_patterns(models[name] for name in sorted(request_side))
    for operation in operations:
        for param in operation.params:
            for pattern in patterns(param.limits):
                check_pattern(pattern, where=f"{file_name}: parameter {param.wire_name!r} of {operation.operation_id}")


def _with_limit_flag(operation: OperationDecl, models: dict[str, ModelDecl]) -> OperationDecl:
    """Mark an operation whose request is checked against a limit: a parameter's, the body's, or a field's of a model the body can carry."""
    limited = any(param.limits is not None and param.limits.checked for param in operation.params)
    bodies = [param.type for param in operation.params if param.location is ParamLocation.BODY]
    limited = limited or any(item.limits is not None and item.limits.checked for name in _closure(bodies, models) for item in models[name].fields)
    return replace(operation, checks_limits=limited)


def _holds_decimal(type_expr: TypeExpr) -> bool:
    """True when a type is a decimal, or a list, map or union holding one (not through a model)."""
    if isinstance(type_expr, ListOf):
        return _holds_decimal(type_expr.item)
    if isinstance(type_expr, MapOf):
        return _holds_decimal(type_expr.value)
    if isinstance(type_expr, UnionOf):
        return any(_holds_decimal(member) for member in type_expr.members)
    return type_expr == DECIMAL


def _with_number_flag(operation: OperationDecl, models: dict[str, ModelDecl]) -> OperationDecl:
    """Mark an operation an answer of which can hold a decimal, at any depth, so it is decoded keeping every digit."""
    decoded = [*operation.return_types, *(branch.body for branch in operation.branches if branch.body is not None)]
    exact = any(_holds_decimal(item) for item in decoded)
    exact = exact or any(_holds_decimal(item.type) for name in _closure(decoded, models) for item in models[name].fields)
    return replace(operation, exact_numbers=exact)


def _with_restricted(operation: OperationDecl, package: str) -> OperationDecl:
    """Attach the operation's row of Amazon's list of restricted operations, which no model file marks."""
    return replace(operation, restricted=restricted_operation(OperationKey(api=package, operation_id=operation.operation_id)))


@lru_cache(maxsize=4)
def _api_versions(spec_models: Path) -> dict[str, int]:
    """Count the versions of each API among the generated files present under ``spec_models``."""
    counts: dict[str, int] = {}
    for relative in GENERATED_FILES:
        path = spec_models / relative
        if path.is_file():
            _, version, _ = _info(_load(path), path.name)
            name = api_name(path.stem, version)
            counts[name] = counts.get(name, 0) + 1
    return counts


def build_file(spec_models: Path, relative: str, *, commit: str) -> GeneratedPackage:
    """Build the package of one model file, its modules not yet formatted.

    Args:
        spec_models: The ``spec/models`` directory.
        relative: The model file, relative to ``spec_models`` (forward slashes).
        commit: The spec commit, written into the ``@generated`` header.

    Returns:
        The unformatted modules and the report.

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
    request_side = _closure(result.request_roots, converter.models)
    request_only = request_side - _closure(result.response_roots, converter.models)
    _check_request_patterns(converter.models, request_side, result.operations, path.name)
    operations = tuple(
        _with_restricted(_with_number_flag(_with_limit_flag(operation, converter.models), converter.models), package) for operation in result.operations
    )
    header = _header(relative, commit)
    models = ModelsModule(
        header=header,
        doc=f"Models of the {title}, version {version}.",
        enums=list(converter.enums.values()),
        models=list(converter.models.values()),
        aliases=list(converter.aliases.values()),
        request_only=frozenset(request_only),
        request_side=frozenset(request_side),
    )
    versioned = _api_versions(spec_models).get(api_name(path.stem, version), 0) > 1
    class_name = client_class_name(path.stem, version, versioned=versioned)
    client_doc = f"Client of the {title}, version {version}.\n\n{description.strip()}".strip()
    client = ClientModule(header=header, doc=client_doc, api=package, class_name=class_name, operations=operations)
    init_doc = f"{escape_docstring(title)}, version {escape_docstring(version)}: the client and its models."
    init = f'{header}\n"""{init_doc}"""\n\nfrom .client import {class_name}\n\n__all__ = ["{class_name}"]\n'
    modules = {"__init__.py": init, "models.py": render_models(models), "client.py": render_client(client)}
    return GeneratedPackage(package=package, modules=modules, report=_report(relative, package, converter, result, document))


def _formatted(packages: list[GeneratedPackage], *, ruff: RuffRunner | None = None) -> list[GeneratedPackage]:
    """Return the packages with every module formatted, all in one batch."""
    batch = {f"{package.package}/{name}": text for package in packages for name, text in package.modules.items()}
    done = format_sources(batch, ruff=ruff)
    return [
        GeneratedPackage(package=package.package, modules={name: done[f"{package.package}/{name}"] for name in package.modules}, report=package.report)
        for package in packages
    ]


def generate_file(spec_models: Path, relative: str, *, commit: str) -> GeneratedPackage:
    """Generate the package of one model file, formatted.

    Args:
        spec_models: The ``spec/models`` directory.
        relative: The model file, relative to ``spec_models`` (forward slashes).
        commit: The spec commit, written into the ``@generated`` header.

    Returns:
        The formatted modules and the report.

    Raises:
        UnhandledConstructError: The file holds a construct the generator does not handle.
    """
    return _formatted([build_file(spec_models, relative, commit=commit)])[0]


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate the SP-API client packages from the vendored models.")
    parser.add_argument("files", nargs="*", help="model files relative to spec/models (default: the generated set)")
    parser.add_argument("--check", action="store_true", help="compare with the files on disk; write nothing")
    parser.add_argument("--root", type=Path, default=_PROJECT_ROOT, help="the project root")
    return parser.parse_args(argv)


def pinned_commit(root: Path) -> str:
    """Return the spec commit ``spec/PINNED`` under ``root`` names, as written there.

    Args:
        root: The project root.

    Returns:
        The file's text without surrounding white space.
    """
    return (root / "spec" / "PINNED").read_text(encoding="utf-8").strip()


def write_or_check(sources: Mapping[Path, str], *, root: Path, check: bool) -> list[str]:
    """Write each file whose text differs from ``sources`` (with ``check``, write nothing).

    Args:
        sources: The text of each generated file, by its path under ``root``.
        root: The project root; the result names the files relative to it.
        check: Compare only.

    Returns:
        The files that differ (written, unless ``check``), relative to ``root`` with ``/`` between
        the parts on every system, in the order of ``sources``.
    """
    drifted: list[str] = []
    for path, text in sources.items():
        if path.exists() and path.read_text(encoding="utf-8") == text:
            continue
        drifted.append(path.relative_to(root).as_posix())
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
    return drifted


def main(argv: list[str] | None = None, *, ruff: RuffRunner | None = None) -> int:
    """Generate (or check) the client packages.

    Args:
        argv: Arguments without the program name; ``sys.argv[1:]`` when None.
        ruff: Runs ruff over the whole batch; :class:`ProjectRuff` when None.

    Returns:
        0 when everything was written (or, with ``--check``, nothing drifted); 1 when ``--check``
        found drift; 2 when the generator refused a construct.
    """
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    root: Path = args.root
    commit = pinned_commit(root)
    target = root / "src" / "lib_amazon_api" / "apis"
    totals = {"operations": 0, "methods": 0, "default rate": 0}
    built: list[GeneratedPackage] = []
    for relative in args.files or GENERATED_FILES:
        try:
            package = build_file(root / "spec" / "models", relative, commit=commit)
        except UnhandledConstructError as exc:
            sys.stderr.write(f"refused: {exc}\n")
            return 2
        sys.stdout.write("\n".join(package.report.lines()) + "\n")
        totals["operations"] += package.report.operations
        totals["methods"] += package.report.methods
        totals["default rate"] += len(package.report.default_rate)
        built.append(package)
    sources = {target / package.package / name: text for package in _formatted(built, ruff=ruff) for name, text in package.modules.items()}
    drifted = write_or_check(sources, root=root, check=args.check)
    if not args.files:
        sys.stdout.write("".join(f"skipped (API removed): {stub}\n" for stub in REMOVED_STUBS))
    sys.stdout.write("total: " + ", ".join(f"{value} {name}" for name, value in totals.items()) + "\n")
    for path in drifted:
        sys.stdout.write(f"{'drifted' if args.check else 'wrote'}: {path}\n")
    return 1 if args.check and drifted else 0
