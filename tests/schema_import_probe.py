"""Run in a fresh interpreter by test_generated_schemas: which schema modules does the registry load?

Prints four lines: the file the library was imported from (so the caller can tell it measured the
tree under test), the generated schema modules loaded after importing the library and reading the
registry, the number of registry rows, and the schema modules loaded after one row's ``load()``.
"""

from __future__ import annotations

import sys

import lib_amazon_api
from lib_amazon_api.schemas._registry import FEEDS, NOTIFICATIONS, REPORTS


def _generated() -> str:
    return ",".join(sorted(name for name in sys.modules if name.startswith("lib_amazon_api.schemas.") and name.count(".") == 3))


def main() -> None:
    """Print the four lines."""
    print(lib_amazon_api.__file__)
    print(_generated())
    print(len(REPORTS) + len(NOTIFICATIONS) + len(FEEDS))
    REPORTS[0].load()
    print(_generated())


if __name__ == "__main__":
    main()
