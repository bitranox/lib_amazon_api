"""The row scanner of iter_rows: strings with and without escapes, brackets inside strings, any piece size."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib_amazon_api.schemas import iter_rows, parse_document
from lib_amazon_api.schemas.reports.vendor_sales_report import SalesByAsin, VendorSalesReport

#: Rows whose undeclared members hold every shape the scanner passes: plain strings, strings with
#: escapes (a quote, a backslash, a unicode escape), brackets and braces inside strings, empty
#: strings and containers, nesting, numbers, literals, and white space between tokens.
ROWS: list[dict[str, object]] = [
    {"asin": "B0PLAIN001", "orderedUnits": 3, "tags": ["a", "", "b c"], "nested": {"k": ["x", {"y": "z"}]}},
    {"asin": "B0ESCAPE01", "note": 'say "hi" \\ back', "u": "caf" + chr(0x00E9) + " " + chr(0x2603), "after": "plain"},
    {"asin": "B0BRACKETS", "text": "[{]}", "more": "}}]]", "list": [[], {}, [[]], "]"]},
    {"asin": "B0NUMBERS1", "n": [1, -2.5, 3e10, True, False, None], "empty": ""},
    {"asin": "B0LASTROW1", "quote": '"', "backslash": "\\", "both": '\\"'},
]
_SRC = Path(__file__).resolve().parent.parent / "src"
DOCUMENT = json.dumps({"reportSpecification": {"reportType": "GET_VENDOR_SALES_REPORT"}, "salesByAsin": ROWS}, indent=1).encode()


def _pieces(content: bytes, size: int) -> list[bytes]:
    return [content[start : start + size] for start in range(0, len(content), size)]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 11, 64, 65536])
def test_each_row_reads_as_the_whole_document_reads_it_in_pieces_of_any_size(size: int) -> None:
    whole = parse_document([DOCUMENT], model=VendorSalesReport).sales_by_asin

    rows = [part.value for part in iter_rows(_pieces(DOCUMENT, size), model=VendorSalesReport) if part.name == "sales_by_asin"]

    assert rows == whole
    assert [row.model_dump(by_alias=True, exclude_none=True) for row in rows if isinstance(row, SalesByAsin)] == ROWS


@pytest.mark.os_agnostic
@pytest.mark.parametrize("size", [1, 4, 65536])
def test_a_member_name_and_a_string_member_end_at_their_closing_quote(size: int) -> None:
    content = b'{"comment": "a [plain] string", "salesByAsin": [{"asin": "B0ONE00001"}], "trailer": "x"}'

    parts = [(part.name, part.value) for part in iter_rows(_pieces(content, size), model=VendorSalesReport)]

    assert parts == [("comment", "a [plain] string"), ("sales_by_asin", SalesByAsin(asin="B0ONE00001")), ("trailer", "x")]


@pytest.mark.os_posix
def test_a_row_of_many_short_strings_costs_no_memory_per_string() -> None:
    # sre keeps about 115 bytes per repetition of a group it may backtrack into: the 4,000,000
    # repetitions of this row (a comma, a string) would add some 450 MB. The scanner's run is
    # possessive and keeps none; the row's bytes and its 2,000,000 strings stay below 100 MB.
    tree = os.pathsep.join([str(_SRC), os.environ.get("PYTHONPATH", "")])
    done = subprocess.run(
        [sys.executable, "-m", "row_scanner_memory_probe"],
        cwd=Path(__file__).parent,
        env={**os.environ, "PYTHONPATH": tree},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    result: dict[str, int | str] = json.loads(done.stdout)
    assert Path(str(result["library"])).resolve().is_relative_to(_SRC.resolve())
    assert result["strings"] == 2_000_000
    assert int(result["rise"]) < 100 * 1024 * 1024
