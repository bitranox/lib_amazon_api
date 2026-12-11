"""Run in a fresh interpreter by test_cli: which heavy modules does one command line load?

Runs ``lib_amazon_api.cli.main`` with the arguments in ``CLI_STARTUP_PROBE_ARGS`` (a JSON list),
then prints two lines to stderr (stdout belongs to the command): the file the CLI was imported
from, so the caller can tell it measured the tree under test, and the comma-separated names of the
heavy modules loaded by then (the SP-API command module, the composition, the configuration, the
command work and every generated package).
"""

from __future__ import annotations

import json
import os
import sys

from lib_amazon_api import cli

_HEAVY = ("lib_amazon_api.cli.sp_api", "lib_amazon_api.composition", "lib_amazon_api.config", "lib_amazon_api.commands")


def _loaded() -> str:
    generated = (name for name in sys.modules if name.startswith("lib_amazon_api.apis.") and not name.startswith("lib_amazon_api.apis._"))
    return ",".join(sorted([*(name for name in _HEAVY if name in sys.modules), *generated]))


def main() -> None:
    """Run the command line, then report what it loaded."""
    code = cli.main(json.loads(os.environ["CLI_STARTUP_PROBE_ARGS"]))
    print(cli.__file__, file=sys.stderr)
    print(_loaded(), file=sys.stderr)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
