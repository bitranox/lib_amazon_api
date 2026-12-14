"""The wiring in :mod:`lib_amazon_api.composition`, against local fake servers."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from sp_api_fakes import FakeClock, Recorded, Reply, local_overrides, make_settings, running_server

from lib_amazon_api.adapters.lwa import LWA_OPERATION
from lib_amazon_api.apis.orders_v0 import OrdersV0Client
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import ConfigurationError
from lib_amazon_api.domain import AuthenticationError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sp_api_fakes import FakeServer

TOKENS_PATH = "/tokens/2021-03-01/restrictedDataToken"
# Orders v0 is deprecated in its model; every call of it warns, which these tests do not examine.
pytestmark = pytest.mark.filterwarnings("ignore:get.* is deprecated in the model:DeprecationWarning")


def _sp_api(request: Recorded) -> Reply:
    if request.path == TOKENS_PATH:
        return Reply(body=json.dumps({"restrictedDataToken": "Atz.sprdt|rdt", "expiresIn": 3600}).encode())
    return Reply(body=json.dumps({"payload": {"AmazonOrderId": "123-1234567-1234567"}}).encode())


@pytest.fixture
def sp() -> Iterator[FakeServer]:
    with running_server(_sp_api) as server:
        yield server


@pytest.fixture
def refusing_lwa() -> Iterator[FakeServer]:
    body = json.dumps({"error": "invalid_grant", "error_description": "The refresh token is invalid"}).encode()
    with running_server(lambda _request: Reply(status=400, body=body)) as server:
        yield server


@pytest.mark.os_agnostic
def test_a_login_with_amazon_refusal_while_asking_for_a_restricted_data_token_keeps_its_own_message(sp: FakeServer, refusing_lwa: FakeServer) -> None:
    # The Tokens API request needs an access token first; when Login with Amazon refuses it, the
    # refusal is about the credentials, not about the Restricted Data Token, and stays as it is.
    transport = sp.owns(create_transport(make_settings(seller_id="SELLER1"), overrides=local_overrides(sp, refusing_lwa, FakeClock())))

    with pytest.raises(AuthenticationError) as caught:
        OrdersV0Client(transport).get_order(order_id="123-1234567-1234567")

    assert caught.value.operation == LWA_OPERATION
    assert str(caught.value) == "Login with Amazon refused the token request (HTTP 400): invalid_grant: The refresh token is invalid"
    assert sp.requests == []


@pytest.mark.os_agnostic
def test_an_override_naming_no_operation_shows_both_key_forms_with_an_example_each(sp: FakeServer) -> None:
    settings = make_settings(rate_limit={"overrides": {"orders_v0.getNothing": {"rate": 1.0, "burst": 1}}})

    with pytest.raises(ConfigurationError) as caught:
        create_transport(settings, overrides=local_overrides(sp, sp, FakeClock()))

    assert str(caught.value) == (
        "[amazon.rate_limit] overrides: 'orders_v0.getNothing' names no operation of a generated client "
        "(write <api>.<operationId> or <api>.<operationId>.<METHOD>, for example orders_v0.getOrder or shipping_v2.linkCarrierAccount.POST)"
    )


@pytest.mark.os_agnostic
def test_a_login_with_amazon_refusal_escapes_the_control_characters_of_its_text(sp: FakeServer) -> None:
    body = json.dumps({"error": "invalid_grant", "error_description": "bad\r\nINFO forged\x1b[2J"}).encode()
    with running_server(lambda _request: Reply(status=400, body=body)) as lwa:
        transport = sp.owns(create_transport(make_settings(seller_id="SELLER1"), overrides=local_overrides(sp, lwa, FakeClock())))
        with pytest.raises(AuthenticationError) as caught:
            OrdersV0Client(transport).get_order(order_id="123-1234567-1234567")

    assert str(caught.value) == "Login with Amazon refused the token request (HTTP 400): invalid_grant: bad\\u000d\\u000aINFO forged\\u001b[2J"
