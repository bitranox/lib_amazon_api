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

A grantless operation needs a token for its scope, and Login with Amazon refuses the sandbox
application's request for one (400 ``invalid_scope``) while it grants the production
application's. So the grantless entries use the production application's credentials, named by
``LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE`` (see :mod:`production_credentials`), and skip
without them. They still go to the sandbox hosts only, with the same two guards.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from production_credentials import PRODUCTION_CREDENTIALS_FILE_VARIABLE
from sandbox_credentials import AppCredentials, find_credentials, read_credentials_file, sandbox_section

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
def grantless_credentials() -> AppCredentials | str:
    """The production application's credentials for grantless tokens, or why there are none."""
    file_name = os.environ.get(PRODUCTION_CREDENTIALS_FILE_VARIABLE, "").strip()
    if not file_name:
        return (
            f"a grantless token needs the production application's credentials ({PRODUCTION_CREDENTIALS_FILE_VARIABLE}): "
            "Login with Amazon refuses the sandbox application's grantless request with 400 invalid_scope"
        )
    return read_credentials_file(file_name, variable=PRODUCTION_CREDENTIALS_FILE_VARIABLE)


@pytest.fixture(scope="session")
def sandbox_transports(
    sandbox_credentials: AppCredentials, grantless_credentials: AppCredentials | str
) -> Iterator[Callable[[Region, GrantlessScope | None], SpApiTransport]]:
    """Return a transport to the sandbox host of a region, for a grantless scope or the refresh token.

    Built once per (region, scope) and closed when the session ends. A grantless scope skips the
    test when the production application's credentials are not configured.
    """
    built: dict[tuple[Region, GrantlessScope | None], SpApiTransport] = {}

    def transport(region: Region, scope: GrantlessScope | None) -> SpApiTransport:
        key = (region, scope)
        if key not in built:
            credentials = sandbox_credentials
            if scope is not None:
                if isinstance(grantless_credentials, str):
                    pytest.skip(grantless_credentials)
                credentials = grantless_credentials
            settings = settings_from_section(sandbox_section(credentials, region))
            built[key] = create_transport(settings, scope=scope, overrides=TransportOverrides(production_endpoint=UNREACHABLE_PRODUCTION))
        return built[key]

    yield transport
    for opened in built.values():
        opened.close()
