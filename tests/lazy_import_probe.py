"""Run in a fresh interpreter by test_generated_packages: which generated modules does an import load?

Prints three lines: the generated modules loaded after importing the library and its ``apis``
package, the client class imported next, and the generated modules loaded after that import.
"""

from __future__ import annotations

import sys

import lib_amazon_api
import lib_amazon_api.apis


def _generated() -> str:
    return ",".join(sorted(name for name in sys.modules if name.startswith("lib_amazon_api.apis.") and not name.startswith("lib_amazon_api.apis._")))


def main() -> None:
    """Print the three lines."""
    assert lib_amazon_api.apis.__name__ == "lib_amazon_api.apis"
    print(_generated())
    # Imported here, not at the top: this import is the one being measured.
    from lib_amazon_api.apis.orders_v0 import OrdersV0Client

    print(OrdersV0Client.__name__)
    print(_generated())


if __name__ == "__main__":
    main()
