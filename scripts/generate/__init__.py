"""The SP-API client generator (development only; never shipped in the wheel).

It reads Amazon's Swagger 2.0 models from ``spec/models`` and writes one package per model file
under ``src/lib_amazon_api/apis``. Run it with ``python scripts/generate_apis.py``.
"""

from __future__ import annotations

from .driver import GENERATED_FILES, REMOVED_STUBS, GeneratedPackage, GenerationReport, build_file, format_sources, generate_file, main
from .jsonutil import UnhandledConstructError

__all__ = [
    "GENERATED_FILES",
    "REMOVED_STUBS",
    "GeneratedPackage",
    "GenerationReport",
    "UnhandledConstructError",
    "build_file",
    "format_sources",
    "generate_file",
    "main",
]
