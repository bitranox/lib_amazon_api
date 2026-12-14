"""The transport against real local sockets: LWA tokens, deadline, retries, rate limits, errors.

Every test builds the transport the way production does (:func:`create_transport`) and points
its two URLs at local fake servers; only the clock, the backoff jitter and the rate limiter are
handed in, through the overrides the composition offers for that.
"""

from __future__ import annotations

import gzip
import importlib
import json
import logging
import os
import pkgutil
import socket
import sys
import time
import urllib.parse
from datetime import timedelta
from http import HTTPMethod
from typing import TYPE_CHECKING, Any

import pytest
from sp_api_fakes import (
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_REFRESH_TOKEN,
    FakeClock,
    FakeServer,
    Hangup,
    Recorded,
    Reply,
    Silent,
    Trickle,
    local_overrides,
    make_settings,
    running_server,
    unclosed_sockets,
)

from lib_amazon_api import apis
from lib_amazon_api.adapters.http import MAX_ANSWER_BYTES, HttpxSender
from lib_amazon_api.adapters.lwa import LwaTokenClient, LwaTokenProvider
from lib_amazon_api.adapters.rate_limiter import MIN_OBSERVED_RATE, CallerIdentity, RateLimiter
from lib_amazon_api.adapters.sp_api_transport import SpApiTransport, TokenSources, TransportTarget
from lib_amazon_api.apis._runtime import UnexpectedResponseError
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.application.operations import HttpRequest, OperationRequest, OperationSpec, RawResponse
from lib_amazon_api.application.retry import RetryPolicy
from lib_amazon_api.composition import TransportOverrides, create_transport
from lib_amazon_api.config import AmazonSettings, ConfigurationError
from lib_amazon_api.domain import (
    AccessToken,
    AmazonApiError,
    ApiError,
    AuthenticationError,
    CallTimeoutError,
    GrantlessScope,
    LwaCredentials,
    LwaGrant,
    NetworkError,
    RateLimitSpec,
    RateSource,
    RequestTimeoutError,
    SandboxOnlyOperationError,
    ThrottledError,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

CLIENT_SECRET = TEST_CLIENT_SECRET
REFRESH_TOKEN = TEST_REFRESH_TOKEN
ITEM = {"asin": "B000TEST01"}
DEADLINE = 1.0
# Thread start-up and a loaded CI host add a little to every measured wait.
DEADLINE_SLACK = 1.5
# A socket timeout ends when the operating system's wait ends, and Windows can end that wait up
# to one timer tick (15.6 ms) before perf_counter reaches it; measured 0.09 ms early on a CI runner.
TIMER_TICK = 0.016


class TokenIssuer:
    """Answers LWA token requests with numbered tokens, or with a scripted refusal."""

    def __init__(self, *, expires_in: int = 3600) -> None:
        self.expires_in = expires_in
        self.issued = 0
        self.refusal: Reply | None = None

    def __call__(self, request: Recorded) -> Reply:
        if self.refusal is not None:
            return self.refusal
        self.issued += 1
        return Reply(body=json.dumps({"access_token": f"Atza|token-{self.issued}", "token_type": "bearer", "expires_in": self.expires_in}).encode())


@pytest.fixture
def issuer() -> TokenIssuer:
    return TokenIssuer()


@pytest.fixture
def lwa(issuer: TokenIssuer) -> Iterator[FakeServer]:
    with running_server(issuer) as server:
        yield server


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def _settings(**changes: Any) -> AmazonSettings:
    http = {"request_timeout": DEADLINE, "lwa_timeout": DEADLINE, "max_retries": 2, "backoff_base": 1.0, "backoff_cap": 8.0}
    return make_settings(**({"seller_id": "SELLER1", "http": http} | changes))


def _transport(
    sp: FakeServer, lwa: FakeServer, clock: FakeClock, *, settings: AmazonSettings | None = None, scope: GrantlessScope | None = None
) -> SpApiTransport:
    overrides = local_overrides(sp, lwa, clock, jitter=lambda: 0.0)
    return sp.owns(create_transport(settings or _settings(), scope=scope, overrides=overrides))


def _catalog(sp: FakeServer, lwa: FakeServer, clock: FakeClock, **kwargs: Any) -> CatalogItems20220401Client:
    return CatalogItems20220401Client(_transport(sp, lwa, clock, **kwargs))


def _ok(body: object = ITEM, headers: dict[str, str] | None = None) -> Reply:
    return Reply(body=json.dumps(body).encode(), headers=headers or {})


def _form(request: Recorded) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(request.body.decode()))


SPEC_POST = OperationSpec(
    api="test_api",
    operation_id="createThing",
    method=HTTPMethod.POST,
    path="/things",
    rate_limit=RateLimitSpec(rate=10.0, burst=10, source=RateSource.MODEL),
)


@pytest.mark.os_agnostic
def test_a_call_carries_the_token_date_and_user_agent(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_ok()]) as sp:
        _catalog(sp, lwa, clock).get_catalog_item(asin="B000TEST01", marketplace_ids=["A1PA6795UKMFR9"])

        sent = sp.requests[0]
        assert sent.headers["x-amz-access-token"] == "Atza|token-1"
        assert sent.headers["x-amz-date"] == "20260101T000000Z"
        assert sent.headers["user-agent"].startswith("lib_amazon_api/")
        assert "Language=Python/" in sent.headers["user-agent"]
        assert (sent.path, sent.query) == ("/catalog/2022-04-01/items/B000TEST01", [("marketplaceIds", "A1PA6795UKMFR9")])


@pytest.mark.os_agnostic
def test_the_refresh_token_grant_is_posted_form_encoded(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_ok()]) as sp:
        _catalog(sp, lwa, clock).get_catalog_item(asin="B000TEST01", marketplace_ids=["X"])

    request = lwa.requests[0]
    assert (request.method, request.path) == ("POST", "/auth/o2/token")
    assert request.headers["content-type"].startswith("application/x-www-form-urlencoded")
    assert _form(request) == {
        "grant_type": "refresh_token",
        "refresh_token": REFRESH_TOKEN,
        "client_id": TEST_CLIENT_ID,
        "client_secret": CLIENT_SECRET,
    }


@pytest.mark.os_agnostic
def test_a_grantless_scope_uses_client_credentials(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_ok()]) as sp:
        _catalog(sp, lwa, clock, scope=GrantlessScope.NOTIFICATIONS).get_catalog_item(asin="A", marketplace_ids=["X"])

    form = _form(lwa.requests[0])
    assert (form["grant_type"], form["scope"]) == ("client_credentials", "sellingpartnerapi::notifications")
    assert "refresh_token" not in form


@pytest.mark.os_agnostic
def test_a_token_is_reused_until_the_refresh_margin(lwa: FakeServer, issuer: TokenIssuer, clock: FakeClock) -> None:
    issuer.expires_in = 600
    settings = _settings(token_cache={"enabled": False, "refresh_margin": 120})
    with running_server([_ok(), _ok(), _ok()]) as sp:
        catalog = _catalog(sp, lwa, clock, settings=settings)
        catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
        clock.advance(470)
        catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
        clock.advance(20)
        catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

        tokens = [request.headers["x-amz-access-token"] for request in sp.requests]
    assert tokens == ["Atza|token-1", "Atza|token-1", "Atza|token-2"]


@pytest.mark.os_agnostic
def test_the_token_file_cache_spares_a_second_process_the_token_request(lwa: FakeServer, clock: FakeClock, tmp_path: Path) -> None:
    settings = _settings(token_cache={"enabled": True, "path": str(tmp_path / "cache" / "tokens.json")})
    with running_server([_ok(), _ok()]) as sp:
        _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])
        _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert [request.headers["x-amz-access-token"] for request in sp.requests] == ["Atza|token-1", "Atza|token-1"]
    assert len(lwa.requests) == 1
    stored = (tmp_path / "cache" / "tokens.json").read_text(encoding="utf-8")
    assert REFRESH_TOKEN not in stored
    assert CLIENT_SECRET not in stored


# Text that cannot go into the x-amz-access-token header: httpx2 raises UnicodeEncodeError for it.
_NOT_HEADER_TEXT = {"separator": "Atza|line" + chr(0x2028) + "break", "accent": "Atza|caf" + chr(0xE9), "space": "Atza|two words"}


@pytest.mark.os_agnostic
@pytest.mark.parametrize("token", _NOT_HEADER_TEXT.values(), ids=_NOT_HEADER_TEXT.keys())
def test_an_lwa_token_that_cannot_be_a_header_value_is_an_authentication_error(clock: FakeClock, token: str) -> None:
    with running_server([Reply(body=json.dumps({"access_token": token, "expires_in": 3600}).encode())]) as lwa, running_server([_ok()]) as sp:
        with pytest.raises(AuthenticationError, match="without a usable access_token"):
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert sp.requests == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize("token", _NOT_HEADER_TEXT.values(), ids=_NOT_HEADER_TEXT.keys())
def test_a_cached_token_that_cannot_be_a_header_value_reads_as_a_miss(lwa: FakeServer, clock: FakeClock, tmp_path: Path, token: str) -> None:
    path = tmp_path / "tokens.json"
    settings = _settings(token_cache={"enabled": True, "path": str(path)})
    with running_server([_ok(), _ok()]) as sp:
        _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])
        stored = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({key: value.replace("Atza|token-1", token) for key, value in stored.items()}), encoding="utf-8")
        _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert [request.headers["x-amz-access-token"] for request in sp.requests] == ["Atza|token-1", "Atza|token-2"]


def _cached(token: str, *, expires_at: str) -> str:
    return json.dumps({"access_token": token, "expires_at": expires_at, "renewed": False})


@pytest.mark.os_agnostic
def test_a_token_file_rewrite_drops_the_entries_of_other_grants_that_can_no_longer_be_used(lwa: FakeServer, clock: FakeClock, tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    expired = (clock.now() - timedelta(seconds=1)).isoformat()
    valid = (clock.now() + timedelta(minutes=30)).isoformat()
    others = {"expired-grant": _cached("Atza|old", expires_at=expired), "valid-grant": _cached("Atza|other", expires_at=valid), "damaged-grant": "{not json"}
    path.write_text(json.dumps(others), encoding="utf-8")
    with running_server([_ok()]) as sp:
        _catalog(sp, lwa, clock, settings=_settings(token_cache={"enabled": True, "path": str(path)})).get_catalog_item(asin="A", marketplace_ids=["X"])

    stored = json.loads(path.read_text(encoding="utf-8"))
    # This grant's new entry, and the other grant's token that is still valid.
    assert len(stored) == 2
    assert stored["valid-grant"] == others["valid-grant"]


@pytest.mark.os_posix
def test_the_token_file_is_readable_by_its_owner_only(lwa: FakeServer, clock: FakeClock, tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    with running_server([_ok()]) as sp:
        _catalog(sp, lwa, clock, settings=_settings(token_cache={"enabled": True, "path": str(path)})).get_catalog_item(asin="A", marketplace_ids=["X"])

    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.os_agnostic
@pytest.mark.parametrize("expires_in", [100000000000000, 86401], ids=["overflowing", "over-a-day"])
def test_an_access_token_lifetime_over_one_day_is_an_authentication_error(lwa: FakeServer, issuer: TokenIssuer, clock: FakeClock, expires_in: int) -> None:
    issuer.expires_in = expires_in
    with running_server([]) as sp:
        with pytest.raises((AuthenticationError, OverflowError)) as refused:
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert sp.requests == []
    assert (type(refused.value), str(refused.value)) == (AuthenticationError, "Login with Amazon answered without a usable access_token and expires_in")


@pytest.mark.os_agnostic
def test_a_refused_token_request_names_lwa_s_reason_and_no_secret(lwa: FakeServer, issuer: TokenIssuer, clock: FakeClock) -> None:
    issuer.refusal = Reply(status=400, body=b'{"error":"invalid_grant","error_description":"The request has an invalid grant parameter"}')
    with running_server([]) as sp:
        with pytest.raises(AuthenticationError, match="invalid_grant: The request has an invalid grant parameter") as caught:
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert sp.requests == []
    assert REFRESH_TOKEN not in str(caught.value)
    assert CLIENT_SECRET not in str(caught.value)


@pytest.mark.os_agnostic
def test_a_refused_access_token_is_replaced_once(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([Reply(status=403, body=b'{"errors":[{"code":"Unauthorized","message":"expired"}]}'), _ok()]) as sp:
        _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert [request.headers["x-amz-access-token"] for request in sp.requests] == ["Atza|token-1", "Atza|token-2"]


@pytest.mark.os_agnostic
def test_a_token_refused_twice_raises_an_authentication_error(lwa: FakeServer, clock: FakeClock) -> None:
    denied = Reply(status=401, body=b'{"errors":[{"code":"Unauthorized","message":"Access to requested resource is denied."}]}')
    with running_server([denied, denied, _ok()]) as sp:
        with pytest.raises(AuthenticationError, match="getCatalogItem answered HTTP 401") as caught:
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(sp.requests) == 2
    assert caught.value.errors[0].code == "Unauthorized"
    assert "Atza|" not in str(caught.value)


@pytest.mark.os_agnostic
def test_a_call_refused_with_a_fresh_token_keeps_that_token(lwa: FakeServer, clock: FakeClock, tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    settings = _settings(token_cache={"enabled": True, "path": str(path)})
    denied = Reply(status=403, body=b'{"errors":[{"code":"Unauthorized","message":"Access to requested resource is denied."}]}')
    with running_server([denied, denied, _ok()]) as sp:
        catalog = _catalog(sp, lwa, clock, settings=settings)
        with pytest.raises(AuthenticationError) as caught:
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
        stored = path.read_text(encoding="utf-8")
        catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

        assert [request.headers["x-amz-access-token"] for request in sp.requests] == ["Atza|token-1", "Atza|token-2", "Atza|token-2"]
    assert len(lwa.requests) == 2
    assert "Atza|token-2" in stored
    assert str(caught.value) == (
        "getCatalogItem answered HTTP 403 twice, the second time with a fresh token; possible causes, which the answer does not tell apart: "
        "the application lacks a role this operation needs, the API is not served on this region's host, "
        "or a grantless operation was called with a seller's refresh token. "
        "Amazon's answer: Unauthorized: Access to requested resource is denied."
    )


_DENIED = Reply(status=403, body=b'{"errors":[{"code":"Unauthorized","message":"Access to requested resource is denied."}]}')


@pytest.mark.os_agnostic
def test_a_permanently_refused_operation_renews_the_token_once_not_per_call(lwa: FakeServer, clock: FakeClock, tmp_path: Path) -> None:
    settings = _settings(token_cache={"enabled": True, "path": str(tmp_path / "tokens.json")})
    with running_server(lambda _request: _DENIED) as sp:
        catalog = _catalog(sp, lwa, clock, settings=settings)
        refusals: list[str] = []
        for _ in range(5):
            with pytest.raises(AuthenticationError) as caught:
                catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
            refusals.append(str(caught.value).split(";")[0])

        tokens = [request.headers["x-amz-access-token"] for request in sp.requests]
    assert len(lwa.requests) == 2
    assert tokens == ["Atza|token-1", "Atza|token-2", "Atza|token-2", "Atza|token-2", "Atza|token-2", "Atza|token-2"]
    assert refusals == [
        "getCatalogItem answered HTTP 403 twice, the second time with a fresh token",
        *["getCatalogItem answered HTTP 403 with a token fetched after an earlier refusal, so a new token would not change the answer"] * 4,
    ]


@pytest.mark.os_agnostic
def test_a_second_process_reads_the_renewed_mark_from_the_shared_cache(lwa: FakeServer, clock: FakeClock, tmp_path: Path) -> None:
    settings = _settings(token_cache={"enabled": True, "path": str(tmp_path / "tokens.json")})
    with running_server(lambda _request: _DENIED) as sp:
        with pytest.raises(AuthenticationError):
            _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])
        with pytest.raises(AuthenticationError, match="with a token fetched after an earlier refusal"):
            _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])

    assert len(lwa.requests) == 2


@pytest.mark.os_agnostic
def test_a_refusal_keeps_the_newer_token_another_process_stored(lwa: FakeServer, clock: FakeClock, tmp_path: Path) -> None:
    path = tmp_path / "tokens.json"
    settings = _settings(token_cache={"enabled": True, "path": str(path)})
    with running_server([_ok(), _DENIED, _ok(), _DENIED, _ok()]) as sp:
        first = _catalog(sp, lwa, clock, settings=settings)
        first.get_catalog_item(asin="A", marketplace_ids=["X"])
        # A second process meets the refusal first and stores the renewed token.
        _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])
        # The first still holds the refused token: its refusal takes the stored one, fetches none.
        first.get_catalog_item(asin="A", marketplace_ids=["X"])

        tokens = [request.headers["x-amz-access-token"] for request in sp.requests]
    assert tokens == ["Atza|token-1", "Atza|token-1", "Atza|token-2", "Atza|token-1", "Atza|token-2"]
    assert len(lwa.requests) == 2
    assert "Atza|token-2" in path.read_text(encoding="utf-8")


@pytest.mark.os_posix
@pytest.mark.skipif(sys.platform != "win32" and os.geteuid() == 0, reason="root writes into a directory without write permission")
def test_a_refused_token_the_cache_cannot_drop_is_not_handed_out_again(
    lwa: FakeServer, clock: FakeClock, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = tmp_path / "cache"
    settings = _settings(token_cache={"enabled": True, "path": str(folder / "tokens.json")})
    with running_server([_ok(), _DENIED, _ok()]) as sp:
        catalog = _catalog(sp, lwa, clock, settings=settings)
        catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
        # Reads still work, but the refused token can no longer be deleted (nor a new one stored).
        folder.chmod(0o555)
        try:
            with caplog.at_level(logging.WARNING, logger="lib_amazon_api.adapters.token_cache"):
                catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
        finally:
            folder.chmod(0o700)

        tokens = [request.headers["x-amz-access-token"] for request in sp.requests]
    assert tokens == ["Atza|token-1", "Atza|token-1", "Atza|token-2"]
    assert len(lwa.requests) == 2
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "could not be written" in warnings[0].getMessage()
    assert "Atza|" not in caplog.text


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("body", "answer"),
    [
        (b'{"errors":[{"code":"Unauthorized","message":"Denied.","details":""},{"code":"Other","message":"x"}]}', "Unauthorized: Denied. (+1 more)"),
        (b"", "no error details"),
        (b"<html>denied</html>", "no error details"),
    ],
    ids=["two-errors", "empty-body", "not-json"],
)
def test_a_call_refused_twice_ends_its_message_with_amazon_s_answer(lwa: FakeServer, clock: FakeClock, body: bytes, answer: str) -> None:
    denied = Reply(status=403, body=body)
    with running_server([denied, denied]) as sp, pytest.raises(AuthenticationError) as caught:
        _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

    assert str(caught.value).endswith(f". Amazon's answer: {answer}")
    assert (caught.value.status, caught.value.operation) == (403, "getCatalogItem")


@pytest.mark.os_agnostic
def test_a_refusal_that_echoes_a_token_keeps_every_token_out_of_the_message(lwa: FakeServer, clock: FakeClock) -> None:
    echoed = f"the token Atza|token-2 of {REFRESH_TOKEN} for client amzn1.oa2-cs.v1.0123abcd and Atz.sprdt|rdt-9, refused"
    denied = Reply(status=403, body=json.dumps({"errors": [{"code": "Unauthorized", "message": echoed}]}).encode())
    with running_server([denied, denied]) as sp:
        with pytest.raises(AuthenticationError) as caught:
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        sent = [request.headers["x-amz-access-token"] for request in sp.requests]
    message = str(caught.value)
    assert sent == ["Atza|token-1", "Atza|token-2"]
    assert [secret for secret in [*sent, REFRESH_TOKEN, CLIENT_SECRET, "amzn1.oa2-cs.v1.0123abcd", "Atz.sprdt|rdt-9"] if secret in message] == []
    assert message.endswith("Amazon's answer: Unauthorized: the token *** of *** for client *** and ***, refused")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("behaviour", [Silent(), Trickle(interval=0.2)], ids=["silent", "trickling"])
def test_the_deadline_bounds_a_peer_that_never_finishes(lwa: FakeServer, clock: FakeClock, behaviour: Silent | Trickle) -> None:
    with running_server([behaviour]) as sp:
        catalog = _catalog(sp, lwa, clock)
        start = time.perf_counter()

        with pytest.raises(RequestTimeoutError, match="getCatalogItem got no complete answer within 1 seconds"):
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

        elapsed = time.perf_counter() - start
        assert DEADLINE - TIMER_TICK <= elapsed < DEADLINE + DEADLINE_SLACK
        assert len(sp.requests) == 1


@pytest.mark.os_agnostic
def test_a_silent_token_endpoint_is_bounded_too(clock: FakeClock) -> None:
    with running_server([Silent()]) as lwa, running_server([]) as sp:
        # Built before the stopwatch starts: a process's first httpx2 client loads the trust
        # store (0.66 s on an idle Windows host), which is setup, not the call the deadline bounds.
        catalog = _catalog(sp, lwa, clock)
        start = time.perf_counter()
        with pytest.raises(RequestTimeoutError, match="lwa-token"):
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
        elapsed = time.perf_counter() - start
        assert DEADLINE - TIMER_TICK <= elapsed < DEADLINE + DEADLINE_SLACK


@pytest.mark.os_agnostic
def test_closing_the_transport_releases_the_api_and_the_token_connections(lwa: FakeServer, clock: FakeClock) -> None:
    def use() -> None:
        with running_server([_ok()]) as sp, _transport(sp, lwa, clock) as transport:
            CatalogItems20220401Client(transport).get_catalog_item(asin="A", marketplace_ids=["X"])

    assert unclosed_sockets(use) == []


@pytest.mark.os_agnostic
def test_a_throttled_call_backs_off_and_retries(lwa: FakeServer, clock: FakeClock) -> None:
    throttled = Reply(status=429, body=b'{"errors":[{"code":"QuotaExceeded","message":"You exceeded your quota."}]}')
    with running_server([throttled, throttled, _ok()]) as sp:
        item = _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert item.asin == "B000TEST01"
        assert len(sp.requests) == 3
    # Jitter 0 gives half of each step: steps 1 s and 2 s; the drained bucket (2/s) has refilled by then.
    assert clock.sleeps == [0.5, 1.0]


@pytest.mark.os_agnostic
def test_a_throttled_answer_empties_the_bucket(lwa: FakeServer, clock: FakeClock) -> None:
    settings = _settings(http={"request_timeout": DEADLINE, "max_retries": 1, "backoff_base": 0.1, "backoff_cap": 0.1})
    with running_server([Reply(status=429), _ok()]) as sp:
        _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])

    # The first call left one of two tokens. The 429 empties the bucket, so after the 0.05 s
    # backoff (0.1 tokens at 2 per second) the retry still waits 0.45 s for a whole token.
    assert clock.sleeps == pytest.approx([0.05, 0.45])


@pytest.mark.os_agnostic
def test_throttling_beyond_the_retry_budget_raises(lwa: FakeServer, clock: FakeClock) -> None:
    throttled = Reply(status=429, body=b'{"errors":[{"code":"QuotaExceeded","message":"You exceeded your quota."}]}')
    with running_server([throttled] * 5) as sp:
        with pytest.raises(ThrottledError, match="QuotaExceeded") as caught:
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(sp.requests) == 3
    assert caught.value.attempts == 3


@pytest.mark.os_agnostic
def test_the_backoff_step_is_capped(lwa: FakeServer, clock: FakeClock) -> None:
    settings = _settings(http={"request_timeout": DEADLINE, "max_retries": 4, "backoff_base": 2.0, "backoff_cap": 5.0})
    with running_server([Reply(status=429)] * 4 + [_ok()]) as sp:
        _catalog(sp, lwa, clock, settings=settings).get_catalog_item(asin="A", marketplace_ids=["X"])

    assert clock.sleeps == [1.0, 2.0, 2.5, 2.5]


@pytest.mark.os_agnostic
def test_a_server_error_on_get_is_retried(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([Reply(status=503), _ok()]) as sp:
        _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(sp.requests) == 2


@pytest.mark.os_agnostic
def test_a_connection_closed_without_an_answer_is_retried_for_get(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([Hangup(), _ok()]) as sp:
        try:
            item = _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])
        except NetworkError as exc:
            pytest.fail(f"the dropped connection was not retried: {exc}")

        assert len(sp.requests) == 2
    assert item.asin == "B000TEST01"
    assert clock.sleeps == [0.5]


@pytest.mark.os_agnostic
def test_a_connection_closed_without_an_answer_is_not_retried_for_post(lwa: FakeServer, clock: FakeClock) -> None:
    request = OperationRequest(spec=SPEC_POST, path="/things", body=b"{}")
    with running_server([Hangup(), _ok()]) as sp:
        with pytest.raises(NetworkError, match="createThing failed before an answer arrived"):
            _transport(sp, lwa, clock).call(request)

        assert len(sp.requests) == 1


# A 200 whose body says it is gzip but is not: httpx2 raises DecodingError while reading it, which
# is a RequestError but no TransportError.
_BROKEN_GZIP = Reply(body=b"this is not gzip", headers={"content-encoding": "gzip"})


@pytest.mark.os_agnostic
def test_an_answer_that_cannot_be_decoded_is_a_network_error_and_retried_for_get(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_BROKEN_GZIP, _ok()]) as sp:
        item = _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(sp.requests) == 2
    assert item.asin == "B000TEST01"


@pytest.mark.os_agnostic
def test_an_answer_that_cannot_be_decoded_is_a_network_error_for_post(lwa: FakeServer, clock: FakeClock) -> None:
    request = OperationRequest(spec=SPEC_POST, path="/things", body=b"{}")
    with running_server([_BROKEN_GZIP, _ok()]) as sp:
        with pytest.raises(NetworkError) as caught:
            _transport(sp, lwa, clock).call(request)

        assert len(sp.requests) == 1
    assert isinstance(caught.value, AmazonApiError)
    # The answer did arrive, so the POST may have been carried out: the message must not say otherwise.
    assert str(caught.value) == "createThing got an answer that could not be read (DecodingError); the request may have been carried out"


@pytest.mark.os_agnostic
def test_a_token_answer_that_cannot_be_decoded_is_retried_like_a_dropped_connection(issuer: TokenIssuer, clock: FakeClock) -> None:
    answers = iter([_BROKEN_GZIP])

    def token_endpoint(request: Recorded) -> Reply:
        return next(answers, None) or issuer(request)

    with running_server(token_endpoint) as lwa, running_server([_ok()]) as sp:
        item = _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(lwa.requests) == 2
        assert sp.requests[0].headers["x-amz-access-token"] == "Atza|token-1"
    assert item.asin == "B000TEST01"


# An answer one byte over the cap once decoded; gzip keeps it small on the wire.
_OVERSIZED = Reply(body=gzip.compress(b"0" * (MAX_ANSWER_BYTES + 1)), headers={"content-encoding": "gzip"})


@pytest.mark.os_agnostic
def test_an_oversized_answer_is_not_sent_again_even_for_get(lwa: FakeServer, clock: FakeClock) -> None:
    # The same request gets the same answer: sending it again only reads another 32 MiB.
    with running_server([_OVERSIZED, _ok()]) as sp:
        with pytest.raises(NetworkError) as caught:
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(sp.requests) == 1
    assert str(caught.value) == "getCatalogItem got an answer larger than 33554432 bytes, which was not read; the request may have been carried out"
    assert caught.value.transient is False
    assert clock.sleeps == []


@pytest.mark.os_agnostic
def test_an_oversized_token_answer_is_not_asked_for_again(clock: FakeClock) -> None:
    def oversized(request: Recorded) -> Reply:
        del request
        return _OVERSIZED

    with running_server(oversized) as lwa, running_server([_ok()]) as sp:
        with pytest.raises(NetworkError, match=r"^lwa-token got an answer larger than 33554432 bytes"):
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(lwa.requests) == 1
        assert sp.requests == []


@pytest.mark.os_agnostic
def test_a_server_error_on_post_is_not_retried_but_a_429_is(lwa: FakeServer, clock: FakeClock) -> None:
    request = OperationRequest(spec=SPEC_POST, path="/things", body=b"{}")
    with running_server([Reply(status=429), Reply(status=500, body=b'{"errors":[{"code":"InternalFailure","message":"x"}]}'), _ok()]) as sp:
        with pytest.raises(ApiError, match="createThing answered HTTP 500: InternalFailure") as caught:
            _transport(sp, lwa, clock).call(request)

        assert [r.method for r in sp.requests] == ["POST", "POST"]
        assert sp.requests[0].headers["content-type"] == "application/json"
    assert caught.value.status == 500


@pytest.mark.os_agnostic
def test_a_client_error_is_raised_with_amazon_s_errors_and_request_id(lwa: FakeServer, clock: FakeClock) -> None:
    body = b'{"errors":[{"code":"InvalidInput","message":"Invalid input","details":"asin"}]}'
    with running_server([Reply(status=400, body=body, headers={"x-amzn-RequestId": "req-1"})]) as sp:
        with pytest.raises(ApiError) as caught:
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(sp.requests) == 1
    assert (caught.value.status, caught.value.request_id, caught.value.errors[0].details) == (400, "req-1", "asin")


@pytest.mark.os_agnostic
def test_a_rate_header_moves_the_bucket(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_ok(headers={"x-amzn-RateLimit-Limit": "0.25"}), _ok(), _ok()]) as sp:
        catalog = _catalog(sp, lwa, clock)
        for _ in range(3):
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

    # The model's 2 per second would make the third call wait 0.5 s; after the header the
    # burst of 2 covers two calls and the third waits for one token at 0.25 per second.
    assert clock.sleeps == [4.0]


@pytest.mark.os_agnostic
def test_a_rate_header_below_the_floor_cannot_stall_the_operation(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_ok(headers={"x-amzn-RateLimit-Limit": "0.0001"}), _ok(), _ok()]) as sp:
        catalog = _catalog(sp, lwa, clock)
        for _ in range(3):
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

    # 0.0001 per second would make the third call wait 10000 s; the floor caps the wait at one
    # token at MIN_OBSERVED_RATE.
    assert clock.sleeps == [pytest.approx(1 / MIN_OBSERVED_RATE)]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("header", "rate", "warned"),
    [("0.0055", MIN_OBSERVED_RATE, True), ("0.0056", 0.0056, False), ("0.0057", 0.0057, False)],
    ids=["just-below", "at", "just-above"],
)
def test_a_header_below_the_floor_is_clamped_and_warned(clock: FakeClock, caplog: pytest.LogCaptureFixture, header: str, rate: float, *, warned: bool) -> None:
    limiter = RateLimiter(clock=clock)
    identity = CallerIdentity(application="app", partner="SELLER1", region="EU")

    with caplog.at_level(logging.WARNING, logger="lib_amazon_api.adapters.rate_limiter"):
        limiter.observe_rate(identity, spec=SPEC_POST, header=header)

    assert MIN_OBSERVED_RATE == 0.0056
    assert limiter.rate_of(identity, spec=SPEC_POST) == rate
    assert [record.levelno for record in caplog.records] == ([logging.WARNING] if warned else [])


@pytest.mark.os_agnostic
def test_the_rate_header_floor_is_the_lowest_rate_a_generated_operation_documents() -> None:
    packages = {module.name for module in pkgutil.iter_modules(apis.__path__) if not module.name.startswith("_")}
    specs = [
        value
        for name in sorted(packages)
        for value in vars(importlib.import_module(f"lib_amazon_api.apis.{name}.client")).values()
        if isinstance(value, OperationSpec)
    ]
    rates = [spec.rate_limit.rate for spec in specs] + [spec.rate_limit.application_rate for spec in specs if spec.rate_limit.application_rate is not None]

    # Every generated package was read; a regenerated model with a lower rate must move the floor.
    assert {spec.api for spec in specs} == packages
    assert min(rates) == MIN_OBSERVED_RATE


@pytest.mark.os_agnostic
def test_a_clamped_rate_header_is_warned_once_per_operation(clock: FakeClock, caplog: pytest.LogCaptureFixture) -> None:
    limiter = RateLimiter(clock=clock)
    identity = CallerIdentity(application="app", partner="SELLER1", region="EU")

    with caplog.at_level(logging.WARNING, logger="lib_amazon_api.adapters.rate_limiter"):
        for header in ("0.0001", "0.001", "0"):
            limiter.observe_rate(identity, spec=SPEC_POST, header=header)

    assert len(caplog.records) == 1
    assert str(SPEC_POST.key) in caplog.records[0].getMessage()
    assert limiter.rate_of(identity, spec=SPEC_POST) == MIN_OBSERVED_RATE


@pytest.mark.os_agnostic
def test_without_a_rate_header_the_model_rate_holds(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_ok(), _ok(), _ok()]) as sp:
        catalog = _catalog(sp, lwa, clock)
        for _ in range(3):
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

    assert clock.sleeps == [0.5]


@pytest.mark.os_agnostic
def test_the_limiter_reports_the_rate_a_header_set(clock: FakeClock) -> None:
    limiter = RateLimiter(clock=clock)
    identity = CallerIdentity(application="app", partner="SELLER1", region="EU")

    limiter.acquire(identity, spec=SPEC_POST)
    limiter.observe_rate(identity, spec=SPEC_POST, header="2.5")

    assert limiter.rate_of(identity, spec=SPEC_POST) == 2.5


@pytest.mark.os_agnostic
def test_one_operation_id_on_two_methods_gets_two_buckets(clock: FakeClock) -> None:
    limiter = RateLimiter(clock=clock)
    identity = CallerIdentity(application="app", partner="SELLER1", region="EU")
    slow = OperationSpec(
        api="shipping",
        operation_id="link",
        method=HTTPMethod.POST,
        path="/l",
        rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL),
    )
    fast = OperationSpec(
        api="shipping",
        operation_id="link",
        method=HTTPMethod.PUT,
        path="/l",
        rate_limit=RateLimitSpec(rate=80.0, burst=100, source=RateSource.MODEL),
    )

    waits = [limiter.acquire(identity, spec=slow), limiter.acquire(identity, spec=fast), limiter.acquire(identity, spec=fast)]

    assert waits == [0.0, 0.0, 0.0]
    assert (limiter.rate_of(identity, spec=slow), limiter.rate_of(identity, spec=fast)) == (1.0, 80.0)


SPEC_APP_WIDE = OperationSpec(
    api="test_api",
    operation_id="listThings",
    method=HTTPMethod.GET,
    path="/things",
    rate_limit=RateLimitSpec(rate=10.0, burst=10, source=RateSource.MODEL, application_rate=1.0),
)


@pytest.mark.os_agnostic
def test_an_application_wide_rate_is_shared_by_every_seller(clock: FakeClock) -> None:
    limiter = RateLimiter(clock=clock)
    seller_a = CallerIdentity(application="app", partner="A", region="EU")
    seller_b = CallerIdentity(application="app", partner="B", region="EU")

    waits = [limiter.acquire(seller_a, spec=SPEC_APP_WIDE), limiter.acquire(seller_b, spec=SPEC_APP_WIDE)]

    # Each seller's own bucket (burst 10) is full; the shared one (1 per second, burst 1) is not.
    assert waits == [0.0, 1.0]


@pytest.mark.os_agnostic
def test_the_sandbox_uses_its_own_rate_and_ignores_rate_headers(clock: FakeClock) -> None:
    limiter = RateLimiter(clock=clock, sandbox=True)
    identity = CallerIdentity(application="app", partner="A", region="EU")

    waits = [limiter.acquire(identity, spec=SPEC_APP_WIDE) for _ in range(16)]
    limiter.observe_rate(identity, spec=SPEC_APP_WIDE, header="0.1")

    # Burst 15, then one token at 5 per second.
    assert waits == [0.0] * 15 + [0.2]
    assert limiter.rate_of(identity, spec=SPEC_APP_WIDE) == 5.0


def _lwa_token(number: int) -> Reply:
    return Reply(body=json.dumps({"access_token": f"Atza|token-{number}", "token_type": "bearer", "expires_in": 3600}).encode())


@pytest.mark.os_agnostic
@pytest.mark.parametrize("failure", [Reply(status=503), Reply(status=429), Hangup()], ids=["server-error", "throttled", "dropped-connection"])
def test_a_failed_token_request_is_retried_with_backoff_before_the_call_is_sent(clock: FakeClock, failure: Reply | Hangup) -> None:
    with running_server([failure, _lwa_token(1)]) as lwa, running_server([_ok()]) as sp:
        item = _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(lwa.requests) == 2
        assert [request.headers["x-amz-access-token"] for request in sp.requests] == ["Atza|token-1"]
    assert item.asin == "B000TEST01"
    assert clock.sleeps == [0.5]


@pytest.mark.os_agnostic
def test_a_failed_token_request_is_retried_for_a_post_too(clock: FakeClock) -> None:
    request = OperationRequest(spec=SPEC_POST, path="/things", body=b"{}")
    with running_server([Hangup(), _lwa_token(1)]) as lwa, running_server([_ok()]) as sp:
        _transport(sp, lwa, clock).call(request)

        assert len(lwa.requests) == 2
        assert [recorded.method for recorded in sp.requests] == ["POST"]


@pytest.mark.os_agnostic
def test_lwa_throttling_beyond_the_retry_budget_is_a_throttled_error_not_bad_credentials(clock: FakeClock) -> None:
    with running_server(lambda _request: Reply(status=429)) as lwa, running_server([]) as sp:
        with pytest.raises(ThrottledError, match="lwa-token answered HTTP 429") as caught:
            _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert sp.requests == []
        assert len(lwa.requests) == 3
    assert not isinstance(caught.value, AuthenticationError)


@pytest.mark.os_agnostic
def test_a_refused_connection_is_a_network_error(lwa: FakeServer, clock: FakeClock) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    overrides = TransportOverrides(endpoint=f"http://127.0.0.1:{port}", lwa_url=lwa.url, clock=clock, limiter=RateLimiter(clock=clock))
    # Windows reports a refused loopback connect only after about 2 s of SYN retries, so the
    # deadline here must be longer than that or the refusal reads as a timeout.
    settings = _settings(http={"request_timeout": 10.0, "max_retries": 0})

    with pytest.raises(NetworkError, match="getCatalogItem failed before an answer arrived"):
        CatalogItems20220401Client(lwa.owns(create_transport(settings, overrides=overrides))).get_catalog_item(asin="A", marketplace_ids=["X"])


@pytest.mark.os_agnostic
def test_an_answer_that_does_not_match_the_model_is_refused(lwa: FakeServer, clock: FakeClock) -> None:
    expected = "getCatalogItem answered with a body that does not match its model: asin"
    with running_server([_ok({"asin": 5})]) as sp, pytest.raises(UnexpectedResponseError, match=expected):
        _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])


@pytest.mark.os_agnostic
@pytest.mark.parametrize("endpoint", ["http://example.com", "ftp://127.0.0.1", "not a url"])
def test_an_endpoint_override_must_be_https_or_loopback(endpoint: str, clock: FakeClock) -> None:
    with pytest.raises(ConfigurationError, match="endpoint must be an https URL"):
        create_transport(_settings(), overrides=TransportOverrides(endpoint=endpoint, clock=clock))


@pytest.mark.os_agnostic
def test_a_transport_needs_a_region_and_credentials() -> None:
    with pytest.raises(ConfigurationError, match="region"):
        create_transport(_settings(region=""))
    with pytest.raises(ConfigurationError, match="client_secret"):
        create_transport(_settings(client_secret=""))


@pytest.mark.os_agnostic
def test_a_transport_without_a_refresh_token_is_a_configuration_error_naming_the_key() -> None:
    with pytest.raises(ConfigurationError) as refused:
        create_transport(_settings(refresh_token=""))

    assert str(refused.value) == "[amazon] refresh_token must be set for calls on behalf of a selling partner (or pass a grantless scope)"


@pytest.mark.os_agnostic
def test_a_grantless_transport_needs_no_refresh_token() -> None:
    with create_transport(_settings(refresh_token=""), scope=GrantlessScope.NOTIFICATIONS) as transport:
        assert transport is not None


SPEC_SANDBOX_ONLY = OperationSpec(
    api="test_api",
    operation_id="createSandboxThing",
    method=HTTPMethod.POST,
    path="/things/sandbox",
    rate_limit=RateLimitSpec(rate=10.0, burst=10, source=RateSource.MODEL),
    sandbox_only=True,
)


@pytest.mark.os_agnostic
def test_a_sandbox_only_operation_is_refused_by_a_production_transport_before_sending(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_ok()]) as sp:
        with pytest.raises(SandboxOnlyOperationError, match="createSandboxThing is sandbox-only"):
            _transport(sp, lwa, clock).call(OperationRequest(spec=SPEC_SANDBOX_ONLY, path="/things/sandbox", body=b"{}"))

        assert sp.requests == []
    assert lwa.requests == []


@pytest.mark.os_agnostic
def test_a_sandbox_only_operation_is_sent_by_a_sandbox_transport(lwa: FakeServer, clock: FakeClock) -> None:
    with running_server([_ok({})]) as sp:
        _transport(sp, lwa, clock, settings=_settings(sandbox=True)).call(OperationRequest(spec=SPEC_SANDBOX_ONLY, path="/things/sandbox", body=b"{}"))

        assert [request.path for request in sp.requests] == ["/things/sandbox"]


@pytest.mark.os_agnostic
def test_the_accept_header_names_the_media_type_the_operation_produces(lwa: FakeServer, clock: FakeClock) -> None:
    spec = OperationSpec(
        api="test_api",
        operation_id="getMessagingActions",
        method=HTTPMethod.GET,
        path="/messages",
        rate_limit=RateLimitSpec(rate=10.0, burst=10, source=RateSource.MODEL),
        accept="application/hal+json",
    )
    with running_server([_ok({}), _ok()]) as sp:
        transport = _transport(sp, lwa, clock)
        transport.call(OperationRequest(spec=spec, path="/messages"))
        _catalog(sp, lwa, clock).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert [request.headers["accept"] for request in sp.requests] == ["application/hal+json", "application/json"]


# The whole-call budget ([amazon.http] call_timeout). The fake clock moves only by the sleeps
# the transport asks for and by what a test advances, so each budget below is spent exactly.

SPEC_SLOW = OperationSpec(
    api="test_api",
    operation_id="listSlowThings",
    method=HTTPMethod.GET,
    path="/slow",
    rate_limit=RateLimitSpec(rate=0.01, burst=1, source=RateSource.MODEL),
)


def _budgeted(call_timeout: float, **http: float) -> AmazonSettings:
    base: dict[str, float] = {"request_timeout": DEADLINE, "lwa_timeout": DEADLINE, "max_retries": 2, "backoff_base": 1.0, "backoff_cap": 8.0}
    return _settings(http=base | http | {"call_timeout": call_timeout})


@pytest.mark.os_agnostic
def test_the_call_budget_defaults_to_600_seconds() -> None:
    assert AmazonSettings().http.call_timeout == 600.0


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("call_timeout", "refused"), [(99.0, True), (100.0, True), (100.5, False)], ids=["below", "equal", "above"])
def test_a_rate_limiter_wait_that_would_overrun_the_budget_is_refused_before_sleeping(
    lwa: FakeServer, clock: FakeClock, call_timeout: float, *, refused: bool
) -> None:
    with running_server([_ok({}), _ok({})]) as sp:
        transport = _transport(sp, lwa, clock, settings=_budgeted(call_timeout))
        transport.call(OperationRequest(spec=SPEC_SLOW, path="/slow"))

        # The bucket (0.01 per second, burst 1) is empty now: the next call waits 100 seconds.
        if refused:
            with pytest.raises(CallTimeoutError, match=r"listSlowThings stopped within its call budget of \d+ seconds: the rate limiter's wait of 100 seconds"):
                transport.call(OperationRequest(spec=SPEC_SLOW, path="/slow"))
        else:
            transport.call(OperationRequest(spec=SPEC_SLOW, path="/slow"))

        assert len(sp.requests) == (1 if refused else 2)
    assert clock.sleeps == ([] if refused else [100.0])


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("failure", "cause"),
    [(Reply(status=503), ApiError), (Reply(status=429), ThrottledError)],
    ids=["server-error", "throttled"],
)
@pytest.mark.parametrize(("call_timeout", "refused"), [(1.4, True), (1.5, True), (2.5, False)], ids=["below", "equal", "above"])
def test_a_backoff_that_would_overrun_the_budget_ends_the_call_without_sleeping(
    lwa: FakeServer, clock: FakeClock, failure: Reply, cause: type[ApiError], call_timeout: float, *, refused: bool
) -> None:
    with running_server([failure, failure, _ok()]) as sp:
        catalog = _catalog(sp, lwa, clock, settings=_budgeted(call_timeout))
        # Jitter 0: backoffs of 0.5 and 1.0 seconds. After the first, 1.0 second of the budget is
        # left at 1.5 and 0.9 at 1.4, which the second backoff would use up.
        if refused:
            with pytest.raises(CallTimeoutError, match="the 1 second backoff before retry 2 would overrun it") as caught:
                catalog.get_catalog_item(asin="A", marketplace_ids=["X"])
            assert type(caught.value.__cause__) is cause
        else:
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

        assert len(sp.requests) == (2 if refused else 3)
    assert clock.sleeps == ([0.5] if refused else [0.5, 1.0])


@pytest.mark.os_agnostic
def test_the_exchange_deadline_shrinks_to_what_the_budget_has_left(clock: FakeClock) -> None:
    def token_after_nine_seconds(_request: Recorded) -> Reply:
        clock.advance(9.0)
        return _lwa_token(1)

    with running_server(token_after_nine_seconds) as lwa, running_server([Silent()]) as sp:
        catalog = _catalog(sp, lwa, clock, settings=_budgeted(10.0, request_timeout=30.0))
        start = time.perf_counter()

        # The token request used 9 of the 10 seconds: the exchange gets 1 second, not 30.
        with pytest.raises(RequestTimeoutError, match="getCatalogItem got no complete answer within 1 seconds"):
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

        elapsed = time.perf_counter() - start
        assert DEADLINE - TIMER_TICK <= elapsed < DEADLINE + DEADLINE_SLACK
        assert len(sp.requests) == 1


@pytest.mark.os_agnostic
def test_a_token_request_gets_no_more_than_the_budget(clock: FakeClock) -> None:
    with running_server([Silent()]) as lwa, running_server([]) as sp:
        catalog = _catalog(sp, lwa, clock, settings=_budgeted(DEADLINE, lwa_timeout=30.0, request_timeout=30.0))
        start = time.perf_counter()

        with pytest.raises(RequestTimeoutError, match="lwa-token got no complete answer within 1 seconds"):
            catalog.get_catalog_item(asin="A", marketplace_ids=["X"])

        elapsed = time.perf_counter() - start
        assert DEADLINE - TIMER_TICK <= elapsed < DEADLINE + DEADLINE_SLACK
        assert sp.requests == []


@pytest.mark.os_agnostic
def test_a_token_request_that_spends_the_budget_stops_the_call_before_it_is_sent(clock: FakeClock) -> None:
    def token_after_the_budget(_request: Recorded) -> Reply:
        clock.advance(10.0)
        return _lwa_token(1)

    with running_server(token_after_the_budget) as lwa, running_server([_ok()]) as sp:
        with pytest.raises(CallTimeoutError, match="getCatalogItem stopped within its call budget of 10 seconds: the next exchange"):
            _catalog(sp, lwa, clock, settings=_budgeted(10.0)).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert sp.requests == []


@pytest.mark.os_agnostic
def test_a_failed_token_request_is_not_retried_past_the_budget(clock: FakeClock) -> None:
    with running_server([Reply(status=503), _lwa_token(1)]) as lwa, running_server([_ok()]) as sp:
        with pytest.raises(CallTimeoutError, match=r"the 0\.5 second backoff before retry 1") as caught:
            _catalog(sp, lwa, clock, settings=_budgeted(0.5)).get_catalog_item(asin="A", marketplace_ids=["X"])

        assert sp.requests == []
        assert len(lwa.requests) == 1
    assert isinstance(caught.value.__cause__, ApiError)
    assert clock.sleeps == []


class _RecordingSender:
    """An :class:`HttpSender` that answers 200 and does not read the call budget itself."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    def close(self) -> None:
        """Nothing to release."""

    def send(self, request: HttpRequest, *, operation: str) -> RawResponse:
        self.sent.append(f"{request.method} {request.url} {operation}")
        return RawResponse(status=200, headers={}, body=b"{}")


class _SlowTokens:
    """An :class:`AccessTokenSource` whose token request takes ``seconds`` of the fake clock."""

    def __init__(self, clock: FakeClock, *, seconds: float) -> None:
        self._clock = clock
        self._seconds = seconds

    def access_token(self) -> AccessToken:
        self._clock.advance(self._seconds)
        return AccessToken(value="Atza|slow", expires_at=self._clock.now() + timedelta(hours=1))

    def can_renew(self, refused: AccessToken) -> bool:
        """Nothing is cached; another token is handed out next."""
        del refused
        return True

    def invalidate(self, refused: AccessToken) -> None:
        """Nothing is cached."""
        del refused

    def close(self) -> None:
        """Nothing to release."""


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("token_seconds", "sent"), [(10.0, False), (9.5, True)], ids=["spent", "left"])
def test_the_transport_checks_the_budget_before_sending_whatever_the_sender(clock: FakeClock, token_seconds: float, *, sent: bool) -> None:
    sender = _RecordingSender()
    target = TransportTarget(
        endpoint="https://sp.example",
        identity=CallerIdentity(application="app", partner="SELLER1", region="EU"),
        user_agent="ua",
        retry=RetryPolicy(max_retries=4, backoff_base=1.0, backoff_cap=30.0),
        call_timeout=10.0,
    )
    transport = SpApiTransport(
        target=target, sender=sender, tokens=TokenSources(access=_SlowTokens(clock, seconds=token_seconds)), limiter=RateLimiter(clock=clock), clock=clock
    )
    request = OperationRequest(spec=SPEC_POST, path="/things", body=b"{}")

    if sent:
        transport.call(request)
    else:
        with pytest.raises(CallTimeoutError, match="createThing stopped within its call budget of 10 seconds: the next exchange"):
            transport.call(request)

    assert sender.sent == (["POST https://sp.example/things createThing"] if sent else [])


class _RenewedMeanwhile:
    """An :class:`HttpSender` whose first exchange is refused while another thread renews the shared token.

    Another thread meeting the same refusal first invalidates T1 and fetches T2; this call's own
    invalidate(T1) then finds T2 already held.
    """

    def __init__(self, provider: LwaTokenProvider, clock: FakeClock) -> None:
        self.provider = provider
        self.clock = clock
        self.tokens: list[str] = []

    def close(self) -> None:
        """Nothing to release."""

    def send(self, request: HttpRequest, *, operation: str) -> RawResponse:
        del operation
        token = dict(request.headers)["x-amz-access-token"]
        self.tokens.append(token)
        if len(self.tokens) > 1:
            return RawResponse(status=200, headers={}, body=json.dumps(ITEM).encode())
        refused = AccessToken(value=token, expires_at=self.clock.now() + timedelta(hours=1))
        assert self.provider.can_renew(refused)
        self.provider.invalidate(refused)
        self.provider.access_token()
        return RawResponse(status=403, headers={}, body=b'{"errors":[{"code":"Unauthorized","message":"expired"}]}')


@pytest.mark.os_agnostic
def test_a_refusal_of_a_token_another_thread_already_replaced_is_sent_again_with_the_new_one(lwa: FakeServer, clock: FakeClock) -> None:
    grant = LwaGrant(LwaCredentials(client_id=TEST_CLIENT_ID, client_secret=CLIENT_SECRET, refresh_token=REFRESH_TOKEN))
    client = LwaTokenClient(sender=HttpxSender(timeout=DEADLINE), url=lwa.url + "/auth/o2/token")
    provider = lwa.owns(LwaTokenProvider(grant=grant, client=client, clock=clock, refresh_margin=60.0))
    sender = _RenewedMeanwhile(provider, clock)
    target = TransportTarget(
        endpoint="https://sp.example",
        identity=CallerIdentity(application="app", partner="SELLER1", region="EU"),
        user_agent="ua",
        retry=RetryPolicy(max_retries=0, backoff_base=1.0, backoff_cap=1.0),
        call_timeout=10.0,
    )
    transport = SpApiTransport(target=target, sender=sender, tokens=TokenSources(access=provider), limiter=RateLimiter(clock=clock), clock=clock)

    item = CatalogItems20220401Client(transport).get_catalog_item(asin="A", marketplace_ids=["X"])

    assert sender.tokens == ["Atza|token-1", "Atza|token-2"]
    assert len(lwa.requests) == 2
    assert item.asin == "B000TEST01"


class _TokensRefusing:
    """An AccessTokenSource whose token request Login with Amazon refuses, counting the requests."""

    def __init__(self, status: int) -> None:
        self.requests = 0
        self._status = status

    def access_token(self) -> AccessToken:
        self.requests += 1
        raise ApiError(status=self._status, operation="lwa-token")

    def can_renew(self, refused: AccessToken) -> bool:
        del refused
        return True

    def invalidate(self, refused: AccessToken) -> None:
        del refused

    def close(self) -> None:
        """Nothing to release."""


class _NeverSends:
    """An HttpSender a call must not reach."""

    def close(self) -> None:
        """Nothing to release."""

    def send(self, request: HttpRequest, *, operation: str) -> RawResponse:
        raise AssertionError(f"{operation} reached the SP-API host for {request.url}")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("status", "requests"), [(400, 1), (503, 3)], ids=["refused-raised-at-once", "server-error-asked-again"])
def test_a_token_request_refusal_not_worth_asking_again_is_raised_at_once(clock: FakeClock, status: int, requests: int) -> None:
    tokens = _TokensRefusing(status)
    target = TransportTarget(
        endpoint="https://sp.example",
        identity=CallerIdentity(application="app", partner="SELLER1", region="EU"),
        user_agent="ua",
        retry=RetryPolicy(max_retries=2, backoff_base=1.0, backoff_cap=1.0, jitter=lambda: 0.0),
        call_timeout=600.0,
    )
    transport = SpApiTransport(target=target, sender=_NeverSends(), tokens=TokenSources(access=tokens), limiter=RateLimiter(clock=clock), clock=clock)

    with pytest.raises(ApiError, match=rf"^lwa-token answered HTTP {status}: ") as raised:
        transport.call(OperationRequest(spec=SPEC_POST, path="/things", body=b"{}"))

    assert (raised.value.status, tokens.requests) == (status, requests)
