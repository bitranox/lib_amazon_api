"""Generate the models of the JSON Schema documents in spec/schemas, and their type registry.

Usage::

    python scripts/generate_schemas.py            # write src/lib_amazon_api/schemas
    python scripts/generate_schemas.py --check    # exit 1 when a committed module drifted

Running this file puts its own directory (``scripts/``) first on ``sys.path``, which is where
the ``generate`` package lives.
"""

from __future__ import annotations

from generate.schemas_driver import main

__all__ = ["main"]

if __name__ == "__main__":
    raise SystemExit(main())
