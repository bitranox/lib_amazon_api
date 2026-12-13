"""Each ``[amazon]`` setting reaches the code it configures, through ``create_transport`` and ``create_document_transfer``.

A setting that is read, validated and documented but never handed to its consumer looks fine
everywhere except in behaviour; each test sets a value that differs from the default and checks
the behaviour that value, and only that value, produces.
"""

from __future__ import annotations

import json
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
from filelock import FileLock
from sp_api_fakes import FakeClock, FakeServer, Recorded, Reply, local_overrides, make_settings, running_server

from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.apis.orders_v0 import OrdersV0Client
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from lib_amazon_api.adapters.sp_api_transport import SpApiTransport

TOKENS_PATH = "/tokens/2021-03-01/restrictedDataToken"
# Orders v0 is deprecated in its model; every call of it warns, which these tests do not examine.
pytestmark = pytest.mark.filterwarnings("ignore:get.* is deprecated in the model:DeprecationWarning")


class SpApi:
    """Login with Amazon, the Tokens API (numbered tokens, an hour each) and any other call, by path."""

    def __init__(self) -> None:
        self.issued = 0

    def __call__(self, request: Recorded) -> Reply:
        if request.path == "/auth/o2/token":
            return Reply(body=b'{"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}')
        if request.path == TOKENS_PATH:
            self.issued += 1
            return Reply(body=json.dumps({"restrictedDataToken": f"Atz.sprdt|rdt-{self.issued}", "expiresIn": 3600}).encode())
        return Reply(body=b'{"payload": {}}')


@pytest.fixture
def sp() -> Iterator[FakeServer]:
    with running_server(SpApi()) as server:
        yield server


def _transport(sp: FakeServer, clock: FakeClock, **changes: Any) -> SpApiTransport:
    return sp.owns(create_transport(make_settings(**changes), overrides=local_overrides(sp, sp, clock)))


def _paths(sp: FakeServer, path: str) -> list[Recorded]:
    return [request for request in sp.requests if request.path == path]


@pytest.mark.os_agnostic
def test_token_cache_lock_timeout_bounds_the_wait_for_a_held_lock(sp: FakeServer, tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with FileLock(path.with_name(path.name + ".lock")):
            held.set()
            release.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    try:
        catalog = CatalogItems20220401Client(_transport(sp, FakeClock(), token_cache={"enabled": True, "path": str(path), "lock_timeout": 0.2}))
        started = time.perf_counter()
        catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
        elapsed = time.perf_counter() - started
    finally:
        release.set()
        holder.join()
    # The read and the write each give up after lock_timeout and count as a miss; the default
    # (10 seconds) would have made the call take 20.
    assert elapsed < 5
    assert len(_paths(sp, "/auth/o2/token")) == 1


@pytest.mark.os_agnostic
def test_token_cache_refresh_margin_also_renews_restricted_data_tokens(sp: FakeServer) -> None:
    clock = FakeClock()
    orders = OrdersV0Client(_transport(sp, clock, seller_id="SELLER1", token_cache={"enabled": False, "refresh_margin": 600.0}))

    orders.get_order(order_id="123-1234567-1234567")
    clock.advance(3600 - 600 + 1)
    orders.get_order(order_id="123-1234567-1234567")

    # With the default margin (60 seconds) the first token would still be used at this point.
    assert len(_paths(sp, TOKENS_PATH)) == 2


@pytest.mark.os_agnostic
def test_http_backoff_base_above_backoff_cap_is_refused_when_the_transport_is_built() -> None:
    settings = make_settings(http={"backoff_base": 40.0, "backoff_cap": 30.0})

    with pytest.raises(ConfigurationError, match=r"^\[amazon\.http\] backoff_base must not exceed backoff_cap$"):
        create_transport(settings)


@pytest.mark.os_agnostic
def test_application_is_put_in_front_of_the_user_agent(sp: FakeServer) -> None:
    CatalogItems20220401Client(_transport(sp, FakeClock(), application="my-tool/1.0")).get_catalog_item(asin="A", marketplace_ids=["X"])

    (call,) = _paths(sp, "/catalog/2022-04-01/items/A")
    assert call.headers["user-agent"].startswith("my-tool/1.0 lib_amazon_api/")
