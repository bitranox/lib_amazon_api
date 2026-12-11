"""The command line against the hosted sandbox, through ``main()`` and the layered configuration.

The credentials reach the command the way a user's would: as ``LIB_AMAZON_API___AMAZON__*``
environment variables, read by lib_layered_config. Every other configuration location (the
``.env`` search, the user, host and app layers) points into the test's temporary directory, so a
developer's own configuration cannot leak in.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from sandbox_credentials import masked

from lib_amazon_api.cli import EXIT_ERROR, EXIT_YES, main
from lib_amazon_api.config import get_config

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sandbox_credentials import SandboxCredentials

pytestmark = [pytest.mark.integration, pytest.mark.local_only, pytest.mark.os_agnostic]

_PREFIX = "LIB_AMAZON_API___AMAZON__"
_LAYER_LOCATIONS = (
    "XDG_CONFIG_HOME",
    "XDG_CONFIG_DIRS",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "HOME",
    "USERPROFILE",
    "LIB_LAYERED_CONFIG_ETC",
    "LIB_LAYERED_CONFIG_MAC_APP_ROOT",
    "LIB_LAYERED_CONFIG_MAC_HOME_ROOT",
    "LIB_LAYERED_CONFIG_PROGRAMDATA",
)


@pytest.fixture
def sandbox_environment(sandbox_credentials: SandboxCredentials, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Configure the command line for the NA sandbox host through environment variables only."""
    for name in _LAYER_LOCATIONS:
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.chdir(tmp_path)
    values = {
        "CLIENT_ID": sandbox_credentials.client_id,
        "CLIENT_SECRET": sandbox_credentials.client_secret,
        "REFRESH_TOKEN": sandbox_credentials.refresh_token,
        "REGION": "NA",
        "SANDBOX": "true",
        "MARKETPLACE_IDS": "US",
        "SELLER_ID": "",
        "TOKEN_CACHE__ENABLED": "false",
        "RESTRICTED_DATA__ENABLED": "false",
    }
    for key, value in values.items():
        monkeypatch.setenv(_PREFIX + key, value)
    get_config.cache_clear()
    yield
    get_config.cache_clear()


def _run(args: list[str], capsys: pytest.CaptureFixture[str], credentials: SandboxCredentials) -> tuple[int, dict[str, object], str]:
    code = main(["--no-traceback", *args])
    captured = capsys.readouterr()
    assert masked(captured.out, credentials) == captured.out, "a credential value reached stdout"
    assert masked(captured.err, credentials) == captured.err, "a credential value reached stderr"
    envelope: dict[str, object] = json.loads(captured.out)
    return code, envelope, captured.err


@pytest.mark.usefixtures("sandbox_environment")
def test_health_answers_yes_with_the_static_marketplace_participations(capsys: pytest.CaptureFixture[str], sandbox_credentials: SandboxCredentials) -> None:
    code, envelope, err = _run(["health", "--json"], capsys, sandbox_credentials)

    assert (code, err, envelope["ok"], envelope["command"]) == (EXIT_YES, "", True, "health")
    # The sellers model's static entry: the US store, participating, under the store name it gives.
    assert envelope["data"] == [
        {"marketplace_id": "ATVPDKIKX0DER", "name": "Amazon.com", "country_code": "US", "participating": True, "store_name": "BestSellerStore"},
    ]


@pytest.mark.usefixtures("sandbox_environment")
def test_catalog_search_reports_the_sandbox_s_refusal_as_an_error_envelope(capsys: pytest.CaptureFixture[str], sandbox_credentials: SandboxCredentials) -> None:
    # No static entry of searchCatalogItems names an identifier (both search by keywords), so the
    # static sandbox matches none and refuses: the command's error path runs end to end.
    code, envelope, _ = _run(["catalog-search", "--identifier", "4006381333931", "--type", "EAN", "-m", "US", "--json"], capsys, sandbox_credentials)

    error = envelope["error"]
    assert (code, envelope["ok"], envelope["command"]) == (EXIT_ERROR, False, "catalog-search")
    assert "HTTP 400" in str(error)
