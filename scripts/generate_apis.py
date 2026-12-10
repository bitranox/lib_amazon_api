"""Generate the SP-API client packages from the vendored models.

Usage::

    python scripts/generate_apis.py            # write the packages of the generated set
    python scripts/generate_apis.py --check    # exit 1 when a committed package drifted

Running this file puts its own directory (``scripts/``) first on ``sys.path``, which is where
the ``generate`` package lives.
"""

from __future__ import annotations

from generate import main

__all__ = ["main"]

if __name__ == "__main__":
    raise SystemExit(main())
