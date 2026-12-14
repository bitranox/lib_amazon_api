"""The HTTP sender: how much of an answer it reads, and what it leaves running after a timeout."""

from __future__ import annotations

import gzip
import threading
import time
from http import HTTPMethod

import pytest
from sp_api_fakes import Reply, Trickle, running_server

from lib_amazon_api.adapters.http import MAX_ANSWER_BYTES, HttpxSender
from lib_amazon_api.application.operations import HttpRequest
from lib_amazon_api.domain import NetworkError, RequestTimeoutError

_DEADLINE = 0.5
# How long a worker left behind by a timeout may go on reading a peer that sends a byte every
# 0.1 seconds (for 20 seconds in all): a few of those bytes, never the whole body.
_WORKER_GRACE = 3.0


def _get(url: str) -> HttpRequest:
    return HttpRequest(method=HTTPMethod.GET, url=url + "/thing", headers={})


@pytest.mark.os_agnostic
def test_an_answer_up_to_the_cap_is_read_whole() -> None:
    body = b"x" * 100_000
    with running_server([Reply(body=body)]) as server:
        sender = server.owns(HttpxSender(timeout=10.0))

        answer = sender.send(_get(server.url), operation="getThing")

    assert (answer.status, answer.body) == (200, body)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("encoding", ["identity", "gzip"])
def test_an_answer_over_the_cap_is_refused_as_unreadable(encoding: str) -> None:
    # Gzip makes the decoded answer, not the bytes on the wire, the one that is too large.
    decoded = b"0" * (MAX_ANSWER_BYTES + 1)
    reply = Reply(body=gzip.compress(decoded), headers={"content-encoding": "gzip"}) if encoding == "gzip" else Reply(body=decoded)
    with running_server([reply]) as server:
        sender = server.owns(HttpxSender(timeout=30.0))

        with pytest.raises(NetworkError, match=r"^getThing got an answer that could not be read \(larger than 33554432 bytes\)"):
            sender.send(_get(server.url), operation="getThing")


def _http_workers() -> set[threading.Thread]:
    return {thread for thread in threading.enumerate() if thread.name == "lib_amazon_api-http"}


@pytest.mark.os_agnostic
def test_a_worker_left_behind_by_a_timeout_stops_reading_a_trickling_peer() -> None:
    before = _http_workers()
    with running_server([Trickle(interval=0.1, length=200)]) as server:
        sender = server.owns(HttpxSender(timeout=_DEADLINE))
        with pytest.raises(RequestTimeoutError):
            sender.send(_get(server.url), operation="getThing")
        left = _http_workers() - before

        deadline = time.monotonic() + _WORKER_GRACE
        while any(worker.is_alive() for worker in left) and time.monotonic() < deadline:
            time.sleep(0.05)
        still_reading = [worker for worker in left if worker.is_alive()]

    assert still_reading == []
