"""The committed schema models: no drift from the generator, one module and one registry row per file, Amazon's examples parse."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, get_args

import pytest
from generate.driver import ProjectRuff
from generate.jsonutil import UnhandledConstructError
from generate.naming import schema_module_name
from generate.schema_types import NOTIFICATION_ROWS, REPORT_ROWS, Evidence, NotificationRow
from generate.schemas_driver import EXAMPLE_FILES, SCHEMA_FILES, UNREAD_FILES, build_registry, build_schema_module, main
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from lib_amazon_api.apis._runtime import RequestModel, ResponseModel
from lib_amazon_api.schemas._entries import Audience, FeedDocument, SchemaEntry
from lib_amazon_api.schemas._registry import FEEDS, NOTIFICATIONS, REPORTS
from lib_amazon_api.schemas.feeds.listings_feed_message_schema_v2 import ListingsFeedMessage
from lib_amazon_api.schemas.feeds.listings_feed_schema_v2 import ListingsFeed
from lib_amazon_api.schemas.notifications.listings_item_status_change_notification import ListingsItemStatusChangeNotification
from lib_amazon_api.schemas.notifications.shipment_tracking_milestone_changed_notification import (
    TrackingMilestoneStatus,
    TrackingMilestoneStatusSubCode,
)
from lib_amazon_api.schemas.reports.account_health_report_2020_11_18 import AccountHealthReport
from lib_amazon_api.schemas.reports.seller_sales_and_traffic_report import SellerSalesAndTrafficReport

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "spec" / "schemas"
SCHEMAS = ROOT / "src" / "lib_amazon_api" / "schemas"
_KINDS = ("feeds", "notifications", "reports")


def _module(relative: str) -> str:
    kind, _, name = relative.partition("/")
    return f"{kind}.{schema_module_name(Path(name).stem)}"


def _entries() -> dict[str, SchemaEntry]:
    return {entry.module: entry for entry in (*REPORTS, *NOTIFICATIONS, *FEEDS)}


def _examples(relative: str) -> list[Any]:
    found: list[Any] = list(json.loads((SPEC / relative).read_text(encoding="utf-8")).get("examples", []))
    instance = SPEC / relative.replace(".json", ".example.json")
    if instance.exists():
        found.append(json.loads(instance.read_text(encoding="utf-8")))
    return found


def _same(given: JsonValue, dumped: JsonValue, path: str = "") -> list[str]:
    """Differences between an example and its dump, a date-time or date written another way counting as equal."""
    if isinstance(given, dict) and isinstance(dumped, dict) and given.keys() == dumped.keys():
        return [problem for key, value in given.items() for problem in _same(value, dumped[key], f"{path}/{key}")]
    if isinstance(given, list) and isinstance(dumped, list) and len(given) == len(dumped):
        return [problem for index, (item, back) in enumerate(zip(given, dumped, strict=True)) for problem in _same(item, back, f"{path}/{index}")]
    return [] if _equal_leaf(given, dumped) else [f"{path}: {given!r} dumped as {dumped!r}"]


def _equal_leaf(given: JsonValue, dumped: JsonValue) -> bool:
    """Equal values of one JSON kind (1 and 1.0 are one number; True and 1 are not), or one moment written two ways."""
    numbers = all(isinstance(value, int | float) and not isinstance(value, bool) for value in (given, dumped))
    if (type(given) is type(dumped) or numbers) and given == dumped:
        return True
    return isinstance(given, str) and isinstance(dumped, str) and _as_moment(given) == _as_moment(dumped) is not None


def _as_moment(text: str) -> object:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


@pytest.mark.os_agnostic
def test_the_generator_reads_every_schema_file_and_names_every_other_file() -> None:
    on_disk = {path.relative_to(SPEC).as_posix() for path in SPEC.rglob("*") if path.is_file()}
    schemas = {name for name in on_disk if name.endswith(".json") and not name.endswith(".example.json")}

    assert set(SCHEMA_FILES) == schemas
    assert (len(SCHEMA_FILES), len(EXAMPLE_FILES), len(UNREAD_FILES)) == (51, 2, 4)
    assert on_disk == set(SCHEMA_FILES) | set(EXAMPLE_FILES) | set(UNREAD_FILES)
    assert [sum(name.startswith(f"{kind}/") for name in SCHEMA_FILES) for kind in _KINDS] == [3, 26, 22]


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
def test_regenerating_every_schema_module_changes_nothing_on_disk_and_formats_in_two_ruff_runs(capsys: pytest.CaptureFixture[str]) -> None:
    ruff = _CountingRuff()

    rc = main(["--check"], ruff=ruff)

    out = capsys.readouterr().out
    assert [line for line in out.splitlines() if line.startswith("drifted:")] == []
    assert rc == 0
    assert "total: 51 modules, 342 models, 88 enums, 34 aliases" in out
    # 51 modules, three subpackage __init__.py files and the registry, plus the two __init__.py
    # files of the scratch layout.
    assert ruff.runs == [("check", 57), ("format", 57)]


@pytest.mark.os_agnostic
def test_every_committed_module_comes_from_one_schema_file_of_the_set() -> None:
    sources: list[str] = []
    for kind in _KINDS:
        for path in sorted((SCHEMAS / kind).glob("*.py")):
            if path.name == "__init__.py":
                continue
            header = path.read_text(encoding="utf-8").splitlines()[:3]
            sources += [line.removeprefix("# Read from spec/schemas/") for line in header if line.startswith("# Read from spec/schemas/")]

    assert sorted(sources) == sorted(SCHEMA_FILES)
    assert sorted(path.name for path in SCHEMAS.glob("*.py")) == [
        "__init__.py",
        "_entries.py",
        "_feeds.py",
        "_notifications.py",
        "_problems.py",
        "_reading.py",
        "_registry.py",
    ]


@pytest.mark.os_agnostic
def test_every_schema_file_has_one_registry_row_and_its_root_loads() -> None:
    entries = _entries()

    assert (len(REPORTS), len(NOTIFICATIONS), len(FEEDS)) == (22, 26, 3)
    assert sorted(entries) == sorted(_module(relative) for relative in SCHEMA_FILES)
    for relative in SCHEMA_FILES:
        entry = entries[_module(relative)]
        text = (SCHEMAS / (entry.module.replace(".", "/") + ".py")).read_text(encoding="utf-8")
        assert f"The document is :class:`{entry.root}`." in text, relative
        assert entry.load() is not None


@pytest.mark.os_agnostic
def test_the_registry_keys_reports_by_type_and_audience_and_notifications_by_type_and_version() -> None:
    reports = {(row.report_type, row.audience) for row in REPORTS}
    pairs = [(row.notification_type, version) for row in NOTIFICATIONS for version in (row.payload_version, *row.extra_payload_versions)]

    assert len(reports) == len(REPORTS)
    assert len(set(pairs)) == len(pairs) == len(NOTIFICATIONS) + 2
    extra = {row.notification_type: row.extra_payload_versions for row in NOTIFICATIONS if row.extra_payload_versions}
    assert extra == {"FEED_PROCESSING_FINISHED": ("1.0",), "REPORT_PROCESSING_FINISHED": ("1.0",)}
    coupons = {row.audience: row.module for row in REPORTS if row.report_type == "GET_COUPON_PERFORMANCE_REPORT"}
    assert coupons == {Audience.SELLER: "reports.seller_coupon_report", Audience.VENDOR: "reports.vendor_coupon_report"}
    issues = {row.payload_version: row.module for row in NOTIFICATIONS if row.notification_type == "LISTINGS_ITEM_ISSUES_CHANGE"}
    assert issues == {
        "1.0": "notifications.listings_item_issues_change_notification",
        "2023-12-13": "notifications.listings_item_issues_change_notification_2023_12_13",
    }
    assert {row.document for row in FEEDS} == set(FeedDocument)


def _rows_changed(file: str, **changes: Any) -> tuple[NotificationRow, ...]:
    """The notification rows with the row of ``file`` changed."""
    assert file in {row.file for row in NOTIFICATION_ROWS}
    return tuple(dataclasses.replace(row, **changes) if row.file == file else row for row in NOTIFICATION_ROWS)


_ISSUES = "notifications/ListingsItemIssuesChangeNotification.json"
_ISSUES_LATER = "notifications/ListingsItemIssuesChangeNotification_2023-12-13.json"
_FEED_FINISHED = "notifications/FeedProcessingFinishedNotification.json"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("rows", "named"),
    [
        (_rows_changed(_ISSUES, extra_payload_versions=("2023-12-13",)), f"LISTINGS_ITEM_ISSUES_CHANGE 2023-12-13: {_ISSUES} and {_ISSUES_LATER}"),
        (_rows_changed(_ISSUES_LATER, payload_version="1.0"), f"LISTINGS_ITEM_ISSUES_CHANGE 1.0: {_ISSUES} and {_ISSUES_LATER}"),
        (
            _rows_changed(_FEED_FINISHED, extra_payload_versions=("1.0", "2020-09-04")),
            f"FEED_PROCESSING_FINISHED 2020-09-04: {_FEED_FINISHED} and {_FEED_FINISHED}",
        ),
        (
            _rows_changed("notifications/B2bAnyOfferChangedNotification.json", extra_payload_versions=("1.0",)),
            "notifications/B2bAnyOfferChangedNotification.json has extra payload versions but no payload version",
        ),
    ],
    ids=["extra-version-of-another-row", "two-rows-one-version", "row-repeats-its-version", "extra-version-without-a-version"],
)
def test_the_generator_refuses_notification_rows_one_type_and_payload_version_cannot_tell_apart(rows: tuple[NotificationRow, ...], named: str) -> None:
    with pytest.raises(UnhandledConstructError) as refused:
        build_registry([], commit="0" * 40, notification_rows=rows)

    assert refused.value.reason == f"notification rows a (type, payload version) cannot tell apart: [{named!r}]"


def _type_fields(relative: str) -> tuple[dict[str, Any], dict[str, Any], list[Any]]:
    """The root schema (a root reference followed), its type field schema, and the root examples."""
    document: dict[str, Any] = json.loads((SPEC / relative).read_text(encoding="utf-8"))
    ref = document.get("$ref") or document.get("#ref")
    root: dict[str, Any] = document["definitions"][ref.rsplit("/", 1)[1]] if ref else document
    properties: dict[str, Any] = root.get("properties", {})
    if relative.startswith("reports/"):
        field: dict[str, Any] = properties.get("reportSpecification", {}).get("properties", {}).get("reportType", {})
    else:
        field = properties.get("NotificationType") or properties.get("notificationType") or {}
    return root, field, document.get("examples", [])


def _example_types(relative: str, examples: list[Any]) -> set[str]:
    if relative.startswith("reports/"):
        return {example.get("reportSpecification", {}).get("reportType") for example in examples} - {None}
    return {example.get("NotificationType", example.get("notificationType")) for example in examples} - {None}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("row", [*REPORT_ROWS, *NOTIFICATION_ROWS], ids=lambda row: row.file)
def test_every_type_row_matches_the_evidence_it_names_in_its_file(row: Any) -> None:
    value: str = getattr(row, "report_type", None) or row.notification_type
    _, field, examples = _type_fields(row.file)
    named = set(field.get("enum", [])) | set(field.get("examples", [])) | _example_types(row.file, examples)
    if row.evidence is Evidence.ENUM:
        assert field.get("enum") == [value]
    elif row.evidence is Evidence.EXAMPLE:
        assert value in set(field.get("examples", [])) | _example_types(row.file, examples)
    elif row.evidence is Evidence.DESCRIPTION:
        assert not named
        document = json.loads((SPEC / row.file).read_text(encoding="utf-8"))
        assert value in document.get("description", "")
    else:
        assert not named, f"{row.file} names {named}: move the row off the docs"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("row", NOTIFICATION_ROWS, ids=lambda row: row.file)
def test_every_payload_version_is_the_one_its_file_names_or_none_where_it_names_none(row: Any) -> None:
    root, _, examples = _type_fields(row.file)
    properties: dict[str, Any] = root.get("properties", {})
    field: dict[str, Any] = properties.get("PayloadVersion") or properties.get("payloadVersion") or {}
    named = set(field.get("examples", [])) | {example.get("PayloadVersion", example.get("payloadVersion")) for example in examples} - {None}

    assert named == ({row.payload_version} if row.payload_version is not None else set())


@pytest.mark.os_agnostic
@pytest.mark.parametrize("relative", [relative for relative in SCHEMA_FILES if _examples(relative)])
def test_every_amazon_example_parses_into_its_model_and_dumps_back_to_itself(relative: str) -> None:
    """56 examples: 54 root examples in 43 schema files and the two feed example documents."""
    adapter: TypeAdapter[Any] = TypeAdapter(_entries()[_module(relative)].load())
    for example in _examples(relative):
        parsed = adapter.validate_python(example)
        dumped = adapter.dump_python(parsed, mode="json", by_alias=True, exclude_unset=True)

        assert _same(example, dumped) == []


@pytest.mark.os_agnostic
def test_the_examples_are_the_ones_the_design_counted() -> None:
    counts = [len(_examples(relative)) for relative in SCHEMA_FILES]

    assert (sum(counts), sum(1 for count in counts if count)) == (56, 45)


@pytest.mark.os_agnostic
def test_the_three_examples_that_break_their_own_schemas_parse_into_the_lenient_models() -> None:
    """A draft-07 validator refuses these three; the parse-only models keep every value."""
    status = ListingsItemStatusChangeNotification.model_validate(_examples("notifications/ListingsItemStatusChangeNotification.json")[0])
    health = AccountHealthReport.model_validate(_examples("reports/accountHealthReport-2020-11-18.json")[0])
    sales = SellerSalesAndTrafficReport.model_validate(_examples("reports/sellerSalesAndTrafficReport.json")[0])

    assert status.notification_type == "LISTINGS_ITEM_STATUS_CHANGE"
    assert not isinstance(status.notification_type, Enum)
    assert "SUSPENDED" in {status.status for status in health.account_statuses or []}
    day = (sales.sales_and_traffic_by_date or [])[3].traffic_by_date
    assert day is not None
    assert day.browser_page_views is None


@pytest.mark.os_agnostic
def test_only_the_feed_and_its_message_are_request_models() -> None:
    kinds: dict[str, set[type]] = {}
    for entry in _entries().values():
        root = entry.load()
        members = get_args(get_args(root)[0]) if isinstance(root, type) is False else (root,)
        for member in members:
            assert isinstance(member, type)
            assert issubclass(member, BaseModel)
            kinds.setdefault(entry.module, set()).add(RequestModel if issubclass(member, RequestModel) else ResponseModel)

    built = {module for module, bases in kinds.items() if bases == {RequestModel}}
    assert built == {"feeds.listings_feed_schema_v2", "feeds.listings_feed_message_schema_v2"}
    assert all(bases == {ResponseModel} for module, bases in kinds.items() if module not in built)


@pytest.mark.os_agnostic
def test_the_feed_example_builds_through_the_strict_models_and_a_delete_with_attributes_is_refused() -> None:
    feed = ListingsFeed.model_validate(_examples("feeds/listings-feed-schema-v2.json")[0])
    message: TypeAdapter[Any] = TypeAdapter(ListingsFeedMessage)

    assert {type(item).__name__ for item in feed.messages} <= {
        "MessagesUpdate",
        "MessagesDelete",
        "MessagesPartialUpdate",
        "MessagesPatch",
    }
    assert feed.header.version == "2.0"
    with pytest.raises(ValidationError, match=r"Extra inputs are not permitted"):
        message.validate_python({"messageId": 1, "sku": "ABC", "operationType": "DELETE", "attributes": {"a": [1]}})


@pytest.mark.os_agnostic
def test_the_241_value_sub_code_enum_is_one_open_enum() -> None:
    assert len(TrackingMilestoneStatusSubCode) == 241
    assert TrackingMilestoneStatus.model_validate({"subCode": "A_CODE_ADDED_LATER"}).sub_code == "A_CODE_ADDED_LATER"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("relative", SCHEMA_FILES)
def test_every_object_and_enum_schema_became_a_class(relative: str) -> None:
    """An independent walk counts the classes each rule should give, and the generator's report must agree."""
    document = json.loads((SPEC / relative).read_text(encoding="utf-8"))
    counted = {"models": 0, "enums": 0}
    _census(document, counted, skip=False)
    # Every oneOf branch fixes its shared discriminator with const, so that property's enum is not generated.
    counted["enums"] -= "oneOf" in json.dumps(document)
    report = build_schema_module(SPEC, relative, commit="0" * 40).report

    assert (report.models, report.enums) == (counted["models"], counted["enums"])


def _census(node: JsonValue, counted: dict[str, int], *, skip: bool) -> None:
    """Count schemas with properties (a oneOf holder excepted) and enums, at every position the generator reads.

    ``contains`` is not walked (the generator does not read it). A two-branch anyOf counts once (the
    merged model); the second branch's properties that the first also declares are not read again.
    """
    if isinstance(node, list):
        for item in node:
            _census(item, counted, skip=skip)
        return
    if not isinstance(node, dict):
        return
    counted["models"] += "properties" in node and "oneOf" not in node and not skip
    counted["enums"] += "enum" in node and not skip
    for key, value in node.items():
        if key in {"properties", "definitions"} and isinstance(value, dict):
            for item in value.values():
                _census(item, counted, skip=skip)
        elif key in {"items", "additionalProperties", "additionalItems", "oneOf"}:
            _census(value, counted, skip=skip)
        elif key == "anyOf":
            _census_any_of(value, counted, skip=skip)


def _census_any_of(branches: JsonValue, counted: dict[str, int], *, skip: bool) -> None:
    # A one-branch anyOf is read as that branch.
    if not isinstance(branches, list) or not branches[1:]:
        _census(branches, counted, skip=skip)
        return
    counted["models"] += 1
    read = [_properties(branch) for branch in branches]
    for index, properties in enumerate(read):
        for name, item in properties.items():
            _census(item, counted, skip=skip or (index > 0 and name in read[0]))


def _properties(branch: JsonValue) -> dict[str, JsonValue]:
    properties = branch.get("properties") if isinstance(branch, dict) else None
    return properties if isinstance(properties, dict) else {}


@pytest.mark.os_agnostic
def test_reading_the_registry_imports_no_schema_module_and_a_load_imports_one() -> None:
    """A fresh interpreter (tests/schema_import_probe.py): the root package and the registry load none of the 51."""
    src = ROOT / "src"
    done = subprocess.run(
        [sys.executable, "-m", "schema_import_probe"],
        cwd=Path(__file__).parent,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(src), os.environ.get("PYTHONPATH", "")])},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    library, before, rows, after = done.stdout.splitlines()
    assert Path(library).resolve().is_relative_to(src.resolve())
    assert (before, rows) == ("", "51")
    assert after == f"lib_amazon_api.schemas.{REPORTS[0].module}"
