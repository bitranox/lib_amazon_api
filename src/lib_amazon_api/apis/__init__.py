"""Generated SP-API clients, one package per Amazon model file, plus their shared runtime.

Every subpackage except ``_runtime`` is written by ``scripts/generate_apis.py``; do not edit it
by hand. Import a client from its package, for example
``from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client``.
:func:`api_names` lists the packages.
"""

from __future__ import annotations

import pkgutil
from functools import lru_cache

__all__ = ["api_names"]


@lru_cache(maxsize=1)
def api_names() -> tuple[str, ...]:
    """Return the name of every generated API package, sorted (``orders_v0``, ``catalog_items_2022_04_01`` ...).

    The one list of what exists: the command line's ``call`` and the ``[amazon.rate_limit]``
    override check both read it.

    Examples:
        >>> "orders_v0" in api_names() and "_runtime" not in api_names()
        True
    """
    return tuple(sorted(module.name for module in pkgutil.iter_modules(__path__) if not module.name.startswith("_")))
