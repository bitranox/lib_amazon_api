"""Run in a fresh interpreter by test_cli: does the command line survive a stdout that cannot encode its text?

Runs ``lib_amazon_api.cli.main`` with the arguments in ``CLI_ENCODING_PROBE_ARGS`` (a JSON list)
against a local fake SP-API whose catalog search names an item in Japanese, and exits with the
command's exit code. The caller sets ``PYTHONIOENCODING`` to the code page Windows gives a
redirected stdout, so a character outside it reaches every output path.
"""

from __future__ import annotations

import json
import os

from sp_api_fakes import FakeClock, Recorded, Reply, local_overrides, make_settings, running_server

from lib_amazon_api.cli import CliEnvironment, main
from lib_amazon_api.composition import create_transport

#: A Japanese item name and an emoji outside the Basic Multilingual Plane: none of it is in cp1252.
ITEM_NAME = "".join(map(chr, (0x65E5, 0x672C, 0x306E, 0x5546, 0x54C1, 0x1F600)))


def _answer(request: Recorded) -> Reply:
    if request.path == "/auth/o2/token":
        return Reply(body=b'{"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}')
    summaries = [{"marketplaceId": "A1PA6795UKMFR9", "itemName": ITEM_NAME}]
    return Reply(body=json.dumps({"numberOfResults": 1, "items": [{"asin": "B000TEST01", "summaries": summaries}]}).encode())


def run() -> int:
    """Run the command line against the fake and return its exit code."""
    settings = make_settings(seller_id="SELLER1", marketplace_ids=["DE"])
    with running_server(_answer) as sp:
        environment = CliEnvironment(
            settings=lambda: settings,
            transports=lambda chosen: create_transport(chosen, overrides=local_overrides(sp, sp, FakeClock())),
        )
        return main(json.loads(os.environ["CLI_ENCODING_PROBE_ARGS"]), environment=environment)


if __name__ == "__main__":
    raise SystemExit(run())
