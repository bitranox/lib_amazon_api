"""Generate the models of Amazon's JSON Schema documents, and the registry that ties them to types.

``build_schema_module`` reads one JSON Schema (draft-07) file from ``spec/schemas`` with the
:class:`~generate.schema.SchemaConverter` in its JSON Schema dialect and returns the module text,
not yet formatted, plus a report. ``main`` builds the modules of :data:`SCHEMA_FILES` one file at
a time (only one parsed schema is held at once), adds the subpackage ``__init__.py`` files and
``_registry.py`` (the rows of :mod:`generate.schema_types` with each file's module and root),
formats everything in one ruff batch, and writes it under ``src/lib_amazon_api/schemas``, or with
``--check`` only compares it with what is on disk.

Direction is decided per file, not per directory: the feed and the feed message are what a caller
builds (:data:`REQUEST_FILES`, strict request models); every report, notification and the feed
processing report is only parsed (lenient models, as Swagger answers are).
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .driver import RuffRunner, format_sources
from .jsonutil import JsonMap, UnhandledConstructError, as_map, get_map
from .limits import check_pattern
from .naming import schema_module_name, schema_root_name
from .render_models import DOCUMENT_REQUIRED_NOTE, ModelsModule, render_models
from .schema import Dialect, SchemaConverter
from .schema_types import FEED_ROWS, NOTIFICATION_ROWS, REPORT_ROWS, NotificationRow
from .text import escape_docstring

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .ir import Limits, ModelDecl

__all__ = [
    "EXAMPLE_FILES",
    "REQUEST_FILES",
    "ROOT_IN_CHILD_NAMES",
    "SCHEMA_FILES",
    "TYPO_REFS",
    "UNREAD_FILES",
    "GeneratedSchema",
    "SchemaReport",
    "SchemaSettings",
    "build_registry",
    "build_schema_module",
    "main",
]

#: The JSON Schema files the repository carries generated modules for, relative to
#: ``spec/schemas``: every one at the pinned commit. Kept as a literal so a file a sync adds or
#: removes shows up as a failing test instead of slipping in or out of the generated set.
SCHEMA_FILES = (
    "feeds/listings-feed-message-schema-v2.json",
    "feeds/listings-feed-processing-report-schema-v2.json",
    "feeds/listings-feed-schema-v2.json",
    "notifications/AnyOfferChangedNotification.json",
    "notifications/B2bAnyOfferChangedNotification.json",
    "notifications/BrandedItemContentChangeNotification.json",
    "notifications/DataKioskQueryProcessingFinishedNotification.json",
    "notifications/DetailPageTrafficEventNotification.json",
    "notifications/FBAInventoryAvailabilityChangeNotification.json",
    "notifications/FBAOutboundShipmentStatusNotification.json",
    "notifications/FeePromotionNotification.json",
    "notifications/FeedProcessingFinishedNotification.json",
    "notifications/FulfillmentOrderStatusNotification.json",
    "notifications/ItemInventoryEventChangeNotification.json",
    "notifications/ItemProductTypeChangeNotification.json",
    "notifications/ItemSalesEventChangeNotification.json",
    "notifications/ListingsItemIssuesChangeNotification.json",
    "notifications/ListingsItemIssuesChangeNotification_2023-12-13.json",
    "notifications/ListingsItemMfnQuantityChange.json",
    "notifications/ListingsItemStatusChangeNotification.json",
    "notifications/OrderChangeNotification.json",
    "notifications/PricingHealthNotification.json",
    "notifications/ProductTypeDefinitionsChangeNotification.json",
    "notifications/ReportProcessingFinishedNotification.json",
    "notifications/ShipmentTrackingMilestoneChangedNotification.json",
    "notifications/TaxInvoiceExportStatusChange.json",
    "notifications/TaxInvoiceIssuanceEligibilityStatusChangeNotification.json",
    "notifications/TaxInvoiceIssuanceStatusNotification.json",
    "notifications/TransactionUpdateNotification.json",
    "reports/accountHealthReport-2020-11-18.json",
    "reports/b2bProductOpportunitiesNotYetOnAmazonReport-2020-11-19.json",
    "reports/b2bProductOpportunitiesRecommendedForYouReport-2020-11-19.json",
    "reports/endUserDataReport.json",
    "reports/marketplaceAsinPageViewMetrics.json",
    "reports/promotionReport.json",
    "reports/sellerCouponReport.json",
    "reports/sellerSalesAndTrafficReport.json",
    "reports/sellingPartnerMarketBasketAnalysisReport.json",
    "reports/sellingPartnerRepeatPurchaseReport.json",
    "reports/sellingPartnerSearchCatalogPerformanceReport.json",
    "reports/sellingPartnerSearchQueryPerformanceReport.json",
    "reports/sellingPartnerSearchTermsReport.json",
    "reports/vendorCouponReport.json",
    "reports/vendorForecastingReport.json",
    "reports/vendorInventoryReport.json",
    "reports/vendorNetPureProductMarginReport.json",
    "reports/vendorRealTimeInventoryReport.json",
    "reports/vendorRealTimeSalesReport.json",
    "reports/vendorRealTimeTrafficReport.json",
    "reports/vendorSalesReport.json",
    "reports/vendorTrafficReport.json",
)

#: Example documents beside the schemas (instances, not schemas): test fixtures, never generated.
EXAMPLE_FILES = (
    "feeds/listings-feed-processing-report-schema-v2.example.json",
    "feeds/listings-feed-schema-v2.example.json",
)

#: The Data Kiosk schemas are GraphQL, not JSON Schema; no module is generated for them and every
#: run names them.
UNREAD_FILES = (
    "data-kiosk/analytics_economics_2024_03_15.graphql",
    "data-kiosk/analytics_salesAndTraffic_2024_04_24.graphql",
    "data-kiosk/analytics_sellerAnalytics_2025_03_31.graphql",
    "data-kiosk/analytics_vendorAnalytics_2024_09_30.graphql",
)

#: The documents a caller builds and uploads: their models are request models. Every other file
#: (reports, notifications, the feed processing report) is only parsed.
REQUEST_FILES = frozenset({"feeds/listings-feed-message-schema-v2.json", "feeds/listings-feed-schema-v2.json"})

#: Roots that write ``#ref`` where they mean ``$ref``. ``#ref`` is no keyword, so a validator
#: accepts any object there; the description and the definitions name the real envelope. Each row
#: is the file and the target; any other ``#ref`` is refused.
TYPO_REFS = {
    # The root carries "#ref": "#/definitions/NotificationResponse" beside "type" and "description".
    "notifications/B2bAnyOfferChangedNotification.json": "#/definitions/NotificationResponse",
}

#: Whether the inline classes under a document's root carry the root's name
#: (``FeePromotionNotificationPayload``) or only the property's (``Payload``). False drops the
#: prefix the module already supplies (longest name 97 characters, median 24); True would follow
#: the owner-plus-property rule of every other inline class (up to 127 characters). Flipping it
#: renames classes only: regenerate and update the tests that name them.
ROOT_IN_CHILD_NAMES = False

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DRAFT_07 = frozenset({"http://json-schema.org/draft-07/schema", "http://json-schema.org/draft-07/schema#"})
_KINDS = ("feeds", "notifications", "reports")
_KIND_DOCS = {
    "feeds": "Models of the feed documents: the feed and its messages (built by the caller) and the processing report (parsed).",
    "notifications": "Models of the notifications Amazon delivers to a subscriber's queue (parsed only).",
    "reports": "Models of the report documents (parsed only).",
}
_PARSE_ONLY = (
    "Parse only: unknown fields are kept, enum values stay open and every field is optional (None when the document leaves it out), "
    "because Amazon's documents do not always match the schema; a field's docstring says when the schema requires it."
)
_BUILT = (
    "The caller builds this document: unknown fields are refused, enum values are strict, required fields must be given, and a "
    "field fixed by the schema defaults to its one value. ``limits_in_requests__`` names the limits a document is checked against "
    "before upload."
)


@dataclass(slots=True)
class SchemaReport:
    """What one schema file produced and what deserves a look.

    Attributes:
        file: The schema file, relative to ``spec/schemas``.
        module: The module, relative to ``lib_amazon_api.schemas``.
        root: The root class or alias.
        request: The document is built by the caller (request models).
        definitions: Definitions in the file.
        models: Model classes written (inline ones included).
        enums: Enum classes written.
        aliases: Aliases written.
        duplicates: Models with the same fields and field types as an earlier one in the file
            (generated as they are, one class per position).
        tuple_items: Arrays whose one-entry list form of ``items`` is read as a list.
        untyped_items: Arrays without ``items``, read as a list of any JSON value.
        undeclared_required: Required names without a property, each a field of any JSON value.
        merged_any_of: ``anyOf`` of several branches merged into one model.
        unions: ``oneOf`` read as a discriminated union.
        ignored_keywords: Keywords left unread.
    """

    file: str
    module: str
    root: str
    request: bool
    definitions: int = 0
    models: int = 0
    enums: int = 0
    aliases: int = 0
    duplicates: int = 0
    tuple_items: list[str] = field(default_factory=list[str])
    untyped_items: list[str] = field(default_factory=list[str])
    undeclared_required: list[str] = field(default_factory=list[str])
    merged_any_of: list[str] = field(default_factory=list[str])
    unions: list[str] = field(default_factory=list[str])
    ignored_keywords: list[str] = field(default_factory=list[str])

    def lines(self) -> list[str]:
        """Return the report as text lines."""
        lines = [
            f"{self.file} -> {self.module}.{self.root} ({'request' if self.request else 'parse only'}): {self.definitions} definitions, "
            f"{self.models} models, {self.enums} enums, {self.aliases} aliases, {self.duplicates} duplicate shapes",
        ]
        lines += [f"  list-form items read as a list: {note}" for note in self.tuple_items]
        lines += [f"  array without items, read as a list of any JSON value: {note}" for note in self.untyped_items]
        lines += [f"  required name without a property, any JSON value: {note}" for note in self.undeclared_required]
        lines += [f"  anyOf merged into one model: {note}" for note in self.merged_any_of]
        lines += [f"  oneOf read as a discriminated union: {note}" for note in self.unions]
        lines += [f"  ignored: {note}" for note in self.ignored_keywords]
        return lines


@dataclass(frozen=True, slots=True)
class GeneratedSchema:
    """One schema file's module text (not yet formatted) and its report.

    Attributes:
        key: The module path relative to the ``schemas`` package (``reports/vendor_sales_report.py``).
        text: The module source.
        report: The report.
    """

    key: str
    text: str
    report: SchemaReport


def _load(path: Path, where: str) -> JsonMap:
    document = as_map(json.loads(path.read_text(encoding="utf-8")), where)
    if document.get("$schema") not in _DRAFT_07:
        raise UnhandledConstructError(where, "not a JSON Schema draft-07 document")
    return document


def _header(source: str, commit: str) -> str:
    # Three lines, worded so that none parses as Python (ruff's commented-out-code check).
    return f"# @generated by scripts/generate_schemas.py; do not edit by hand.\n# Read from {source}\n# at spec commit {commit}."


def _limit_patterns(limits: Limits | None) -> list[str]:
    if limits is None:
        return []
    return ([limits.pattern] if limits.pattern is not None else []) + _limit_patterns(limits.items)


def _duplicates(models: list[ModelDecl]) -> int:
    seen: set[tuple[tuple[str, bool, str], ...]] = set()
    count = 0
    for model in models:
        shape = tuple((item.json_name, item.required, repr(item.type)) for item in model.fields)
        count += shape in seen
        seen.add(shape)
    return count


def _module_doc(document: JsonMap, relative: str, root: str, *, request: bool) -> str:
    title = document.get("title")
    named = f"{title} ({relative})" if isinstance(title, str) else relative
    return f"Models of the JSON Schema {named}.\n\nThe document is :class:`{root}`. {_BUILT if request else _PARSE_ONLY}"


@dataclass(frozen=True, slots=True)
class SchemaSettings:
    """The hand-kept choices the generator applies per file (the module constants by default).

    Attributes:
        request_files: The files whose documents the caller builds (:data:`REQUEST_FILES`).
        typo_refs: The ``#ref`` override table (:data:`TYPO_REFS`).
        root_in_child_names: See :data:`ROOT_IN_CHILD_NAMES`.
    """

    request_files: frozenset[str] = REQUEST_FILES
    typo_refs: Mapping[str, str] = field(default_factory=lambda: dict(TYPO_REFS))
    root_in_child_names: bool = ROOT_IN_CHILD_NAMES


def build_schema_module(spec_schemas: Path, relative: str, *, commit: str, settings: SchemaSettings | None = None) -> GeneratedSchema:
    """Build the module of one JSON Schema file, not yet formatted.

    Args:
        spec_schemas: The ``spec/schemas`` directory.
        relative: The file, relative to ``spec_schemas`` (forward slashes).
        commit: The spec commit, written into the ``@generated`` header.
        settings: The per-file choices; :class:`SchemaSettings` defaults when None.

    Returns:
        The module key, its unformatted text and the report.

    Raises:
        UnhandledConstructError: The file holds a construct the generator does not handle, or a
            request document holds a keyword only answers may leave unread.
    """
    path = spec_schemas / relative
    where = path.name
    document = _load(path, where)
    converter = SchemaConverter(document, where=where, dialect=Dialect.JSON_SCHEMA)
    converter.convert_definitions()
    chosen = SchemaSettings() if settings is None else settings
    root = converter.convert_root(
        document, name=schema_root_name(path.stem), typo_ref=chosen.typo_refs.get(relative), root_in_child_names=chosen.root_in_child_names
    )
    request = relative in chosen.request_files
    names = frozenset(converter.models)
    if request:
        if converter.ignored_keywords:
            raise UnhandledConstructError(where, f"a document the caller builds leaves keywords unread: {converter.ignored_keywords}")
        for model in converter.models.values():
            for item in model.fields:
                for pattern in _limit_patterns(item.limits):
                    check_pattern(pattern, where=f"{model.origin}/properties/{item.json_name}")
    module = ModelsModule(
        header=_header(f"spec/schemas/{relative}", commit),
        doc=_module_doc(document, relative, root, request=request),
        enums=list(converter.enums.values()),
        models=list(converter.models.values()),
        aliases=list(converter.aliases.values()),
        request_only=names if request else frozenset(),
        request_side=names if request else frozenset(),
        request_rules=False,
        required_note=DOCUMENT_REQUIRED_NOTE,
    )
    kind, _, _ = relative.partition("/")
    module_name = schema_module_name(path.stem)
    report = SchemaReport(file=relative, module=f"{kind}.{module_name}", root=root, request=request)
    report.definitions = len(get_map(document, "definitions", where)) if "definitions" in document else 0
    report.models, report.enums, report.aliases = len(converter.models), len(converter.enums), len(converter.aliases)
    report.duplicates = _duplicates(list(converter.models.values()))
    report.tuple_items, report.untyped_items = list(converter.tuple_items), list(converter.untyped_items)
    report.merged_any_of, report.undeclared_required = list(converter.merged_any_of), list(converter.undeclared_required)
    report.unions, report.ignored_keywords = list(converter.unions), list(converter.ignored_keywords)
    return GeneratedSchema(key=f"{kind}/{module_name}.py", text=render_models(module), report=report)


def _row_text(kind: str, file: str, entries: dict[str, SchemaReport], fields: str) -> str:
    report = entries.get(file)
    if report is None:
        raise UnhandledConstructError(file, f"a {kind} row for a file that is not generated")
    return f"    {kind}(module={report.module!r}, root={report.root!r}, {fields}),"


def _version_clashes(rows: tuple[NotificationRow, ...]) -> list[str]:
    """Name every (type, payload version) pair that selects two notification rows, and extra versions on a row without one.

    A row without a payload version is keyed (type, any version), so two such rows of one type
    clash too; a row naming one version twice clashes with itself.
    """
    owners: dict[tuple[str, str | None], str] = {}
    clashes: list[str] = []
    for row in rows:
        if row.payload_version is None and row.extra_payload_versions:
            clashes.append(f"{row.file} has extra payload versions but no payload version")
        for version in (row.payload_version, *row.extra_payload_versions):
            key = (row.notification_type, version)
            if key in owners:
                clashes.append(f"{row.notification_type} {version or 'any version'}: {owners[key]} and {row.file}")
            else:
                owners[key] = row.file
    return clashes


def build_registry(reports: list[SchemaReport], *, commit: str, notification_rows: tuple[NotificationRow, ...] = NOTIFICATION_ROWS) -> str:
    """Return the text of ``_registry.py``: one row per generated file, from :mod:`generate.schema_types`.

    Args:
        reports: The reports of every generated module.
        commit: The spec commit, written into the ``@generated`` header.
        notification_rows: The notification rows; those of :mod:`generate.schema_types` unless a
            test passes others.

    Returns:
        The module source (not yet formatted).

    Raises:
        UnhandledConstructError: A (type, payload version) pair two notification rows select (extra
            payload versions included), extra versions on a row without a payload version, a file
            without a row, a row without a file, or a file with two rows.
    """
    clashes = _version_clashes(notification_rows)
    if clashes:
        raise UnhandledConstructError("schema_types.py", f"notification rows a (type, payload version) cannot tell apart: {clashes}")
    entries = {report.file: report for report in reports}
    rows = [row.file for row in (*REPORT_ROWS, *notification_rows, *FEED_ROWS)]
    missing = sorted(set(entries) - set(rows))
    twice = sorted({file for file in rows if rows.count(file) > 1})
    if missing or twice:
        raise UnhandledConstructError("schema_types.py", f"files without a type row: {missing}; files with two rows: {twice}")
    lines = [
        _header("every JSON Schema file in spec/schemas", commit),
        '"""Which schema module models which report type, notification type and payload version, and feed document."""',
        "",
        "from lib_amazon_api.schemas._entries import Audience, FeedDocument, FeedSchema, NotificationSchema, ReportSchema",
        "",
        '__all__ = ["FEEDS", "NOTIFICATIONS", "REPORTS"]',
        "",
        "#: One row per report schema file.",
        "REPORTS: tuple[ReportSchema, ...] = (",
    ]
    for row in REPORT_ROWS:
        audience = "None" if row.audience is None else f"Audience.{row.audience.upper()}"
        lines.append(_row_text("ReportSchema", row.file, entries, f"report_type={row.report_type!r}, audience={audience}"))
    lines += [")", "", "#: One row per notification schema file.", "NOTIFICATIONS: tuple[NotificationSchema, ...] = ("]
    for row in notification_rows:
        fields = f"notification_type={row.notification_type!r}, payload_version={row.payload_version!r}"
        if row.extra_payload_versions:
            fields += f", extra_payload_versions={row.extra_payload_versions!r}"
        lines.append(_row_text("NotificationSchema", row.file, entries, fields))
    lines += [")", "", "#: One row per feed schema file.", "FEEDS: tuple[FeedSchema, ...] = ("]
    for row in FEED_ROWS:
        document = f"FeedDocument.{row.document.upper().replace(' ', '_')}"
        lines.append(_row_text("FeedSchema", row.file, entries, f"feed_type={row.feed_type!r}, document={document}"))
    lines.append(")")
    return "\n".join(lines) + "\n"


def _package_init(kind: str, modules: list[str], commit: str) -> str:
    listing = "\n".join(f"- ``{name}``" for name in sorted(modules))
    doc = escape_docstring(f"{_KIND_DOCS[kind]}\n\nOne module per schema file; import a model from its module:\n\n{listing}")
    return f'{_header(f"spec/schemas/{kind}/", commit)}\n"""{doc}\n"""\n\n__all__: list[str] = []\n'


def build_all(spec_schemas: Path, files: tuple[str, ...], *, commit: str) -> tuple[dict[str, str], list[SchemaReport]]:
    """Build every module of ``files``, the subpackage ``__init__.py`` files and the registry, unformatted.

    Files are read one at a time; only the module texts are kept.

    Args:
        spec_schemas: The ``spec/schemas`` directory.
        files: The schema files, relative to ``spec_schemas``.
        commit: The spec commit.

    Returns:
        Module key to source text, and the reports in file order.

    Raises:
        UnhandledConstructError: A construct the generator does not handle, or a registry row problem.
    """
    sources: dict[str, str] = {}
    reports: list[SchemaReport] = []
    for relative in files:
        built = build_schema_module(spec_schemas, relative, commit=commit)
        sources[built.key] = built.text
        reports.append(built.report)
    for kind in _KINDS:
        modules = [key.removeprefix(f"{kind}/").removesuffix(".py") for key in sources if key.startswith(f"{kind}/")]
        sources[f"{kind}/__init__.py"] = _package_init(kind, modules, commit)
    sources["_registry.py"] = build_registry(reports, commit=commit)
    return sources, reports


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate the models of the JSON Schema documents in spec/schemas.")
    parser.add_argument("--check", action="store_true", help="compare with the files on disk; write nothing")
    parser.add_argument("--root", type=Path, default=_PROJECT_ROOT, help="the project root")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, ruff: RuffRunner | None = None) -> int:
    """Generate (or check) the schema modules and the registry.

    Args:
        argv: Arguments without the program name; ``sys.argv[1:]`` when None.
        ruff: Runs ruff over the whole batch; the project's ruff when None.

    Returns:
        0 when everything was written (or, with ``--check``, nothing drifted); 1 when ``--check``
        found drift; 2 when the generator refused a construct.
    """
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    root: Path = args.root
    commit = (root / "spec" / "PINNED").read_text(encoding="utf-8").strip()
    target = root / "src" / "lib_amazon_api" / "schemas"
    try:
        sources, reports = build_all(root / "spec" / "schemas", SCHEMA_FILES, commit=commit)
    except UnhandledConstructError as exc:
        sys.stderr.write(f"refused: {exc}\n")
        return 2
    for report in reports:
        sys.stdout.write("\n".join(report.lines()) + "\n")
    sys.stdout.write("".join(f"skipped (not JSON Schema): {name}\n" for name in UNREAD_FILES))
    totals = (sum(report.models for report in reports), sum(report.enums for report in reports), sum(report.aliases for report in reports))
    sys.stdout.write(f"total: {len(reports)} modules, {totals[0]} models, {totals[1]} enums, {totals[2]} aliases\n")
    drifted: list[str] = []
    for key, text in format_sources(sources, ruff=ruff, package="schemas").items():
        path = target / key
        if path.exists() and path.read_text(encoding="utf-8") == text:
            continue
        drifted.append(str(path.relative_to(root)).replace("\\", "/"))
        if not args.check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
    for path in drifted:
        sys.stdout.write(f"{'drifted' if args.check else 'wrote'}: {path}\n")
    return 1 if args.check and drifted else 0
