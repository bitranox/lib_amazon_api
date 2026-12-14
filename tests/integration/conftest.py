"""Fixtures of the sandbox integration tests: the credentials and one transport per region and scope.

A test using these fixtures calls Amazon's hosted sandbox (``sandbox.sellingpartnerapi-*.amazon.com``)
and nothing else of Amazon's but Login with Amazon. The read-only production tests
(``test_live_production_readonly.py``) bring their own fixtures and credentials (see
:mod:`production_credentials`). Without credentials (see
:mod:`sandbox_credentials`) every such test skips and says what to set. The tests carry the markers
``integration`` and ``local_only``, so ``make test`` and CI never run them; ``make testintegration``
does.

Two guards keep production out: the settings switch Restricted Data Tokens off (the library would
request them from the production host), and the transports get an unreachable loopback address
as their production endpoint, so a production request that slipped through fails instead of
reaching Amazon.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sandbox_credentials import AppCredentials, find_credentials, sandbox_section

from lib_amazon_api.composition import TransportOverrides, create_transport
from lib_amazon_api.config import settings_from_section

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from lib_amazon_api.adapters.sp_api_transport import SpApiTransport
    from lib_amazon_api.domain import GrantlessScope, Region

#: Where a production request would go: a loopback port nothing listens on (the discard port).
UNREACHABLE_PRODUCTION = "http://127.0.0.1:9"


@pytest.fixture(scope="session")
def sandbox_credentials() -> AppCredentials:
    """The sandbox application's credentials; skips the test when none are configured."""
    found = find_credentials()
    if isinstance(found, str):
        pytest.skip(found)
    return found


@pytest.fixture(scope="session")
def sandbox_transports(sandbox_credentials: AppCredentials) -> Iterator[Callable[[Region, GrantlessScope | None], SpApiTransport]]:
    """Return a transport to the sandbox host of a region, for a grantless scope or the refresh token.

    Built once per (region, scope) and closed when the session ends.
    """
    built: dict[tuple[Region, GrantlessScope | None], SpApiTransport] = {}

    def transport(region: Region, scope: GrantlessScope | None) -> SpApiTransport:
        key = (region, scope)
        if key not in built:
            settings = settings_from_section(sandbox_section(sandbox_credentials, region))
            built[key] = create_transport(settings, scope=scope, overrides=TransportOverrides(production_endpoint=UNREACHABLE_PRODUCTION))
        return built[key]

    yield transport
    for opened in built.values():
        opened.close()
