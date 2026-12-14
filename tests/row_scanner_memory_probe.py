"""Run in a fresh interpreter by test_row_scanner: how far reading one long row raises peak memory.

Usage: ``python -m row_scanner_memory_probe``. Reads a document of one row that holds 2,000,000
one-letter strings with ``iter_rows`` and prints one JSON object: the strings the row came back
with, how many bytes the peak resident memory rose, and the file the library was imported from
(so the caller can tell it measured the tree under test). POSIX only: it reads
``resource.getrusage``.
"""

from __future__ import annotations

import json
import resource
import sys

import lib_amazon_api
from lib_amazon_api.domain.documents import DocumentLimits
from lib_amazon_api.schemas import iter_rows
from lib_amazon_api.schemas.reports.vendor_sales_report import SalesByAsin, VendorSalesReport

__all__: list[str] = []

STRINGS = 2_000_000
ROW = b'{"asin": "B0MANY0001", "z": [' + b'"a",' * (STRINGS - 1) + b'"a"]}'
# ru_maxrss counts bytes on macOS and KiB elsewhere.
UNIT = 1 if sys.platform == "darwin" else 1024

before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * UNIT
parts = list(iter_rows([b'{"salesByAsin": [', ROW, b"]}"], VendorSalesReport, limits=DocumentLimits(max_row_bytes=len(ROW))))
rise = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * UNIT - before
row = parts[0].value
strings = len(row.model_extra["z"]) if isinstance(row, SalesByAsin) and row.model_extra else 0
print(json.dumps({"strings": strings, "rise": rise, "library": lib_amazon_api.__file__}))
