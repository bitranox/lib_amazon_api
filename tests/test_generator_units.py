"""The generator's naming, text and rate rules, each pinned on the inputs the models contain."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cpu_cost import growth_ratio
from generate.driver import api_title, format_sources
from generate.naming import enum_member_name, package_name, safe_identifier, snake_case
from generate.rates import DEFAULT_BURST, DEFAULT_RATE, OVERRIDES, ModelRate, RateOverride, RateParse, decide_rate, parse_model_rate
from generate.text import docstring_lines, escape_docstring

SPEC_MODELS = Path(__file__).resolve().parent.parent / "spec" / "models"
TWO_COLUMN = "**Usage Plan:**\n\n| Rate (requests per second) | Burst |\n| ---- | ---- |\n| {rate} | {burst} |\n\nMore text."
PLAN_TABLE = (
    "**Usage plan:**\n\n| Plan type | Rate (requests per second) | Burst |\n| ---- | ---- | ---- |\n"
    "|Default| 5 | 10 |\n|Selling partner specific| Variable | Variable |\n"
)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("marketplaceIds", "marketplace_ids"),
        ("NextToken", "next_token"),
        ("x-amzn-IdempotencyKey", "x_amzn_idempotency_key"),
        ("ASIN", "asin"),
        ("sellerSKU", "seller_sku"),
        ("2022-04-01", "n2022_04_01"),
    ],
)
def test_json_names_become_snake_case(name: str, expected: str) -> None:
    assert snake_case(name) == expected


@pytest.mark.os_agnostic
def test_a_run_of_capitals_costs_the_same_per_letter_at_any_length() -> None:
    # An acronym split that starts a match at every capital of a run scans the rest of the run
    # from each one: its cost grows with the square of the run.
    short, long = "A" * 250, "A" * 2000

    ratio = growth_ratio(lambda: snake_case(short), len(short), lambda: snake_case(long), len(long))

    assert ratio < 3, f"8x the capitals cost {ratio:.2f}x as much CPU time per letter"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("The Selling Partner API for Transfers.", "Selling Partner API for Transfers"),
        ("The Selling Partner API for CustomerFeedback", "Selling Partner API for CustomerFeedback"),
        ("Selling Partner API for Tokens ", "Selling Partner API for Tokens"),
        ("Selling Partner API for Catalog Items", "Selling Partner API for Catalog Items"),
    ],
)
def test_a_model_title_loses_a_leading_the_and_a_trailing_period(raw: str, expected: str) -> None:
    assert api_title(raw) == expected


@pytest.mark.os_agnostic
def test_no_generated_docstring_repeats_the_or_ends_the_title_with_a_period() -> None:
    texts = [path.read_text(encoding="utf-8") for path in sorted((SPEC_MODELS.parent.parent / "src" / "lib_amazon_api" / "apis").glob("*/*.py"))]

    assert not [text for text in texts if "of the The " in text or '"""The Selling' in text or "., version" in text]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", ["type", "id", "format", "self", "json", "model_dump", "class", "match"])
def test_reserved_names_get_a_trailing_underscore(name: str) -> None:
    assert safe_identifier(name) == f"{name}_"


@pytest.mark.os_agnostic
def test_an_ordinary_name_stays_as_it_is() -> None:
    assert safe_identifier("asin") == "asin"


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("stem", "version", "expected"),
    [
        ("catalogItems_2022-04-01", "2022-04-01", "catalog_items_2022_04_01"),
        ("catalogItemsV0", "v0", "catalog_items_v0"),
        ("fbaInbound", "v1", "fba_inbound_v1"),
        ("appIntegrations-2024-04-01", "2024-04-01", "app_integrations_2024_04_01"),
        ("deliveryShipmentInvoiceV2022-07-01", "2022-07-01", "delivery_shipment_invoice_2022_07_01"),
        ("shippingV2", "v2", "shipping_v2"),
        ("sales", "v1", "sales_v1"),
        ("InvoicesApiModel_2024-06-19", "2024-06-19", "invoices_2024_06_19"),
    ],
)
def test_package_names_come_from_the_stem_and_info_version(stem: str, version: str, expected: str) -> None:
    assert package_name(stem, version) == expected


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("value", "expected"), [("productTypes", "PRODUCT_TYPES"), ("PT01", "PT01"), ("", "EMPTY"), ("None", "NONE"), ("2D", "VALUE_2_D")])
def test_enum_member_names(value: str, expected: str) -> None:
    assert enum_member_name(value) == expected


@pytest.mark.os_agnostic
def test_a_triple_quote_cannot_end_the_docstring_early() -> None:
    escaped = escape_docstring('says """stop""" here')

    assert '"""' not in escaped


@pytest.mark.os_agnostic
def test_escaped_text_is_ascii_and_reads_back_as_the_original() -> None:
    original = "caf" + chr(0xE9) + " " + chr(0x4E2D) + " back" + chr(92) + "slash"

    escaped = escape_docstring(original)

    assert escaped.isascii()
    assert escaped.encode("ascii").decode("unicode_escape") == original


@pytest.mark.os_agnostic
def test_typographic_punctuation_becomes_ascii() -> None:
    assert escape_docstring(chr(0x201C) + "a" + chr(0x201D) + " " + chr(0x2014) + " it" + chr(0x2019) + "s") == '"a" - it\'s'


@pytest.mark.os_agnostic
def test_long_lines_wrap_and_bullets_keep_a_hanging_indent() -> None:
    text = "* " + " ".join(["word"] * 40)

    lines = docstring_lines(text, width=40)

    assert len(lines) > 1
    assert all(len(line) <= 40 for line in lines)
    assert all(line.startswith("  word") for line in lines[1:])


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("rate", "burst", "expected_rate"), [("2", "2", 2.0), (".5", "10", 0.5), ("0.0056", "20", 0.0056)])
def test_the_two_column_table_is_parsed(rate: str, burst: str, expected_rate: float) -> None:
    parsed = parse_model_rate(TWO_COLUMN.format(rate=rate, burst=burst))

    assert parsed == ModelRate(kind=RateParse.NUMERIC, rate=expected_rate, burst=int(burst))


@pytest.mark.os_agnostic
def test_the_placeholder_row_states_no_rate() -> None:
    assert parse_model_rate(TWO_COLUMN.format(rate="n", burst="n")).kind is RateParse.PLACEHOLDER


@pytest.mark.os_agnostic
def test_the_plan_type_table_takes_the_default_row() -> None:
    assert parse_model_rate(PLAN_TABLE) == ModelRate(kind=RateParse.NUMERIC, rate=5.0, burst=10)


@pytest.mark.os_agnostic
def test_a_rate_table_in_an_unknown_form_is_refused() -> None:
    with pytest.raises(ValueError, match="none of the known forms"):
        parse_model_rate("| Rate (requests per second) | Burst | Notes |\n|---|---|---|\n| 1 | 2 | x |")


@pytest.mark.os_agnostic
def test_no_rate_anywhere_gets_the_default() -> None:
    decision = decide_rate(ModelRate(kind=RateParse.PLACEHOLDER), None)

    assert (decision.rate, decision.burst, decision.source) == (DEFAULT_RATE, DEFAULT_BURST, "default")


@pytest.mark.os_agnostic
def test_an_override_row_wins_over_the_model() -> None:
    decision = decide_rate(ModelRate(kind=RateParse.NUMERIC, rate=5.0, burst=10), RateOverride(source="page", rate=5.0, burst=5, application_rate=100.0))

    assert (decision.rate, decision.burst, decision.source, decision.application_rate) == (5.0, 5, "override", 100.0)


@pytest.mark.os_agnostic
def test_an_override_with_only_an_application_rate_keeps_the_model_rate() -> None:
    decision = decide_rate(ModelRate(kind=RateParse.NUMERIC, rate=2.0, burst=2), RateOverride(source="page", application_rate=500.0))

    assert (decision.rate, decision.burst, decision.source, decision.application_rate) == (2.0, 2, "model", 500.0)


@pytest.mark.os_agnostic
def test_every_override_row_cites_its_page() -> None:
    assert OVERRIDES
    assert all(row.source.startswith("https://developer-docs.amazon/") for row in OVERRIDES.values())


def _descriptions() -> list[str]:
    found: list[str] = []
    for path in sorted(SPEC_MODELS.rglob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        for item in document["paths"].values():
            found.extend(operation.get("description", "") for method, operation in item.items() if method in {"get", "put", "post", "delete", "patch"})
    return found


@pytest.mark.os_agnostic
def test_the_rate_forms_across_every_model_match_the_facts_file() -> None:
    """sp-api-facts.md section 4: 307 two-column + 2 plan-type tables, 5 placeholders, 80 without."""
    descriptions = _descriptions()

    kinds = [parse_model_rate(text).kind for text in descriptions]

    assert len(descriptions) == 394
    assert kinds.count(RateParse.NUMERIC) == 309
    assert kinds.count(RateParse.PLACEHOLDER) == 5
    assert kinds.count(RateParse.NONE) == 80


def _operations() -> dict[tuple[str, str], str]:
    """(file name, operationId) -> description, over every model file."""
    found: dict[tuple[str, str], str] = {}
    for path in sorted(SPEC_MODELS.rglob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        for item in document["paths"].values():
            for method, operation in item.items():
                if method in {"get", "put", "post", "delete", "patch"}:
                    found[(path.name, operation["operationId"])] = operation.get("description", "")
    return found


#: Every operation that states no rate in its model nor on a rate-limit page, by model file. The
#: facts file (section 4) counts 41 as well, but names generateShipLabels where the External
#: Fulfillment page gives it 1 / 5, and leaves out submitFulfillmentOrderStatusUpdate, which that
#: page lists with "-". It also counts both Product Type Definitions operations as page-only (46),
#: though their models state 5 / 10, so here they are corrections (13) and page-only rows are 44.
RATE_LESS = {
    "actionItems_2026-06-01.json": {"listActionItems", "getActionItem", "dismissActionItem"},
    "actionPlans_2026-06-01.json": {"getActionPlan", "listActionPlans", "createActionPlan"},
    "awd_2024-05-09.json": {"listReplenishmentOrders", "createReplenishmentOrder", "getReplenishmentOrder", "confirmReplenishmentOrder"},
    "externalFulfillmentLocation_2026-07-30.json": {"createSandboxLocation"},
    "externalFulfillmentShipments_2024-09-11.json": {"createSandboxShipment", "updateSandboxShipment"},
    "fbaInventory.json": {"createInventoryItem", "deleteInventoryItem", "addInventory"},
    "financeRemittance-2026-03-17.json": {"getRemittanceHeaders", "getRemittance"},
    "financesInvoices_2026-06-25.json": {"getInvoiceHeaders", "getInvoice"},
    "fulfillmentOutbound_2020-07-01.json": {"submitFulfillmentOrderStatusUpdate"},
    "fulfillmentOutbound_2026-07-04.json": {"updateOrderStatus", "updatePackage"},
    "InvoicesApiModel_2024-06-19.json": {
        "getInvoicesAttributes",
        "getInvoicesDocument",
        "getInvoicesExports",
        "createInvoicesExport",
        "getInvoicesExport",
        "getGovernmentInvoiceStatus",
        "createGovernmentInvoice",
        "getGovernmentInvoiceDocument",
        "getInvoices",
        "getInvoice",
    },
    "messaging.json": {"sendInvoice"},
    "messaging_2026-04-20.json": {
        "listAutomationConfigurations",
        "createAutomationConfiguration",
        "getAutomationConfiguration",
        "updateAutomationConfiguration",
    },
    "tracking_2026-01-30.json": {"getShipmentTracking"},
    "vendorDirectFulfillmentSandboxData_2021-10-28.json": {"generateOrderScenarios", "getOrderScenarios"},
}


@pytest.mark.os_agnostic
def test_every_override_row_names_an_operation_of_its_model() -> None:
    assert set(OVERRIDES) <= set(_operations())


@pytest.mark.os_agnostic
def test_the_override_table_holds_every_rate_page_row_that_changes_something() -> None:
    """13 rows correct the model, 44 fill a rate the model lacks, 16 add an application-wide rate."""
    operations = _operations()
    corrected = filled = with_application_rate = 0
    for key, row in OVERRIDES.items():
        model = parse_model_rate(operations[key])
        if row.rate is not None or row.burst is not None:
            assert (row.rate, row.burst) != (model.rate, model.burst), f"{key} repeats the model"
            corrected += model.kind is RateParse.NUMERIC
            filled += model.kind is not RateParse.NUMERIC
        with_application_rate += row.application_rate is not None

    assert (len(OVERRIDES), corrected, filled, with_application_rate) == (68, 13, 44, 16)


@pytest.mark.os_agnostic
def test_only_the_rate_less_operations_get_the_default() -> None:
    defaults = {key for key, text in _operations().items() if decide_rate(parse_model_rate(text), OVERRIDES.get(key)).source == "default"}

    assert defaults == {(file, operation) for file, names in RATE_LESS.items() for operation in names}
    assert len(defaults) == 41


@pytest.mark.os_agnostic
def test_one_batch_sorts_each_module_s_imports_into_stdlib_third_party_and_first_party() -> None:
    source = "import pydantic\nfrom lib_amazon_api.apis import _runtime\nimport os\n\n__all__ = ['b',   'a']\n"

    done = format_sources({"pkg_a/models.py": source, "pkg_b/client.py": source})

    expected = 'import os\n\nimport pydantic\n\nfrom lib_amazon_api.apis import _runtime\n\n__all__ = ["a", "b"]\n'
    assert done == {"pkg_a/models.py": expected, "pkg_b/client.py": expected}


@pytest.mark.os_agnostic
def test_the_batch_formats_with_the_project_s_line_length() -> None:
    call = "value = some_function_name(first_argument_value, second_argument_value, third_argument_value, fourth_argument)\n"

    assert 88 < len(call) <= 160
    assert format_sources({"pkg/models.py": call}) == {"pkg/models.py": call}


@pytest.mark.os_agnostic
def test_a_source_that_does_not_parse_is_refused() -> None:
    with pytest.raises(RuntimeError, match="ruff format failed"):
        format_sources({"pkg/models.py": "def broken(:\n"})
