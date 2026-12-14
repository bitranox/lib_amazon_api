"""Feed and report document transfers retried against a local storage fake that fails on purpose.

One server plays the SP-API (handing out numbered presigned URLs), one the storage service. The
storage fake follows a plan: it drops the connection in the middle of the body, answers 503 or
403, ignores the ``Range`` header (a 200 with the whole document), or honours it (a 206). The
tests check that the bytes that come out are exactly the document, nothing duplicated or lost,
how many requests each server saw, and what the fake clock slept.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
from sp_api_fakes import Cut, FakeClock, FakeServer, Hangup, Recorded, Reply, Silent, local_overrides, make_settings

from lib_amazon_api.adapters.documents_http import HttpxDocumentTransfer
from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import TransportOverrides, create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.documents import URL_REUSE_SECONDS, FeedDocuments, ReportDocuments
from lib_amazon_api.domain import DocumentError

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from lib_amazon_api.application.ports import DocumentTransfer
    from lib_amazon_api.config import AmazonSettings

# Hash output does not compress, so the gzip form is as long as the content and a cut in the
# middle of it falls in the middle of the deflate stream.
DOCUMENT = b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(9375))
REPORT_ID = "amzn1.spdoc.1.4.eu.DOC"
FEED_ID = "amzn1.tortuga.4.eu.FEED"
_RANGE = re.compile(r"bytes=([0-9]+)-")

Step = Callable[[bytes, int], Reply | Cut | Hangup | Silent]


def honour() -> Step:
    """Answer with the content from the byte asked for: a 206 with its Content-Range, or the whole of it."""

    def step(content: bytes, start: int) -> Reply | Cut | Hangup:
        if not start:
            return Reply(body=content, content_type="text/plain")
        headers = {"content-range": f"bytes {start}-{len(content) - 1}/{len(content)}"}
        return Reply(status=206, body=content[start:], headers=headers, content_type="text/plain")

    return step


def ignore() -> Step:
    """Answer 200 with the whole content, whatever range was asked for."""
    return lambda content, _start: Reply(body=content, content_type="text/plain")


def cut(at: int) -> Step:
    """Answer as :func:`honour` would, but drop the connection after ``at`` bytes of the body."""

    def step(content: bytes, start: int) -> Reply | Cut | Hangup:
        rest = content[start:]
        status, headers = (206, {"content-range": f"bytes {start}-{len(content) - 1}/{len(content)}"}) if start else (200, {})
        return Cut(body=rest[:at], length=len(rest), status=status, headers=headers)

    return step


def status(code: int) -> Step:
    """Answer ``code`` with a small XML error."""
    return lambda _content, _start: Reply(status=code, body=b"<Error/>", content_type="application/xml")


def hangup() -> Step:
    """Read the request and close the connection without an answer."""
    return lambda _content, _start: Hangup()


def silent() -> Step:
    """Read the request and never answer, so the socket timeout ends the attempt."""
    return lambda _content, _start: Silent()


@dataclass
class Storage:
    """Serves ``content`` for every GET and takes every PUT, each request by the next step of ``plan``.

    Once the plan is used up, every request is answered as :func:`honour` would. ``late`` moves
    the fake clock forward while a request with that index is served (the URL grows old).
    """

    content: bytes
    plan: list[Step]
    clock: FakeClock
    late: dict[int, float] = field(default_factory=dict[int, float])
    served: int = 0

    def __call__(self, request: Recorded) -> Reply | Cut | Hangup | Silent:
        self.clock.advance(self.late.get(self.served, 0.0))
        self.served += 1
        step = self.plan.pop(0) if self.plan else honour()
        if request.method == "PUT":
            answer = step(b"", 0)
            return Reply(body=b"") if isinstance(answer, Reply) and answer.status < 300 else answer
        return step(self.content, _start_of(request))


class SpApi:
    """Answers getReportDocument, getFeedDocument and createFeedDocument with numbered URLs to ``storage_url``."""

    def __init__(self, storage_url: str, *, compression: str | None = None) -> None:
        self.storage_url = storage_url
        self.compression = compression
        self.issued = 0

    def __call__(self, request: Recorded) -> Reply:
        if request.path == "/auth/o2/token":
            return Reply(body=b'{"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}')
        self.issued += 1
        url = f"{self.storage_url}/doc?X-Amz-Signature=sig{self.issued}"
        if request.path == "/feeds/2021-06-30/documents":
            return Reply(body=json.dumps({"feedDocumentId": FEED_ID, "url": url}).encode())
        answer: dict[str, Any] = {"url": url}
        key = "reportDocumentId" if request.path.startswith("/reports/") else "feedDocumentId"
        answer[key] = request.path.rsplit("/", 1)[1]
        if self.compression is not None:
            answer["compressionAlgorithm"] = self.compression
        return Reply(body=json.dumps(answer).encode())


@dataclass
class World:
    """The two servers, the fake clock both the transport and the transfer read, and the helpers."""

    storage: FakeServer
    sp: FakeServer
    clock: FakeClock
    reports: ReportDocuments
    feeds: FeedDocuments
    reports_client: ReportsClient

    def document_calls(self) -> list[str]:
        """The SP-API calls that handed out a URL, in order."""
        return [request.path for request in self.sp.requests if request.path != "/auth/o2/token"]

    def starts(self) -> list[int]:
        """The first byte each storage request asked for: its Range header's, or 0 without one."""
        return [_start_of(request) for request in self.storage.requests]

    def signatures(self) -> list[str]:
        """The URL each storage request went to, by its numbered signature."""
        return [dict(request.query)["X-Amz-Signature"] for request in self.storage.requests]


def _start_of(request: Recorded) -> int:
    """The first byte a request asked for: its Range header's, or 0 without one."""
    found = _RANGE.fullmatch(request.headers.get("range", ""))
    return int(found.group(1)) if found else 0


def _settings(**documents: float) -> AmazonSettings:
    http = {"request_timeout": 5.0, "lwa_timeout": 5.0, "max_retries": 0}
    return make_settings(http=http, documents={"socket_timeout": 5.0, "max_retries": 4, "backoff_base": 1.0, "backoff_cap": 30.0, **documents})


@pytest.fixture
def world_for() -> Iterator[Callable[..., World]]:
    """Return a factory that starts both servers with a plan; everything stops after the test."""
    stack: list[tuple[FakeServer, FakeServer]] = []

    def build(
        plan: list[Step],
        *,
        content: bytes = DOCUMENT,
        compression: str | None = None,
        settings: AmazonSettings | None = None,
        late: dict[int, float] | None = None,
    ) -> World:
        clock = FakeClock()
        chosen = settings or _settings()
        storage = FakeServer(Storage(content=content, plan=list(plan), clock=clock, late=late or {}))
        sp = FakeServer(SpApi(storage.url, compression=compression))
        storage.start()
        sp.start()
        stack.append((storage, sp))
        transport = sp.owns(create_transport(chosen, overrides=local_overrides(sp, sp, clock)))
        transfer = sp.owns(create_document_transfer(chosen, overrides=TransportOverrides(endpoint=sp.url)))
        policy = create_document_policy(chosen, overrides=TransportOverrides(clock=clock, jitter=lambda: 0.0))
        reports = ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=policy)
        feeds = FeedDocuments(feeds=FeedsClient(transport), transfer=transfer, policy=policy)
        return World(storage=storage, sp=sp, clock=clock, reports=reports, feeds=feeds, reports_client=ReportsClient(transport))

    yield build
    for storage, sp in stack:
        sp.stop()
        storage.stop()


def _report_bytes(world: World, how: str, target: Path) -> bytes:
    if how == "save":
        world.reports.save(REPORT_ID, target=target)
        return target.read_bytes()
    if how == "chunks":
        return b"".join(world.reports.chunks(REPORT_ID))
    with world.reports.download(REPORT_ID) as content:
        return b"".join(content)


_HOW = ["save", "chunks", "report-content"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("how", _HOW)
def test_a_download_dropped_mid_body_continues_from_the_next_byte(world_for: Callable[..., World], how: str, tmp_path: Path) -> None:
    world = world_for([cut(150_000)])

    got = _report_bytes(world, how, tmp_path / "report.bin")

    # The resume starts at the bytes handed on before the drop: the HTTP client gives up the
    # piece it was still filling, which the second request then brings.
    assert got == DOCUMENT
    assert world.starts()[0] == 0
    assert 0 < world.starts()[1] <= 150_000
    assert world.signatures() == ["sig1", "sig1"]
    assert world.document_calls() == [f"/reports/2021-06-30/documents/{REPORT_ID}"]
    assert world.clock.sleeps == [0.5]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("how", _HOW)
def test_a_storage_service_that_ignores_the_range_is_read_again_without_repeating_bytes(world_for: Callable[..., World], how: str, tmp_path: Path) -> None:
    world = world_for([cut(150_000), ignore()])

    got = _report_bytes(world, how, tmp_path / "report.bin")

    assert got == DOCUMENT
    assert len(world.starts()) == 2
    assert 0 < world.starts()[1] <= 150_000


@pytest.mark.os_agnostic
@pytest.mark.parametrize("second", ["honours-range", "ignores-range"])
def test_gzip_content_decompresses_across_a_resume_with_the_same_state(world_for: Callable[..., World], second: str, tmp_path: Path) -> None:
    stored = gzip.compress(DOCUMENT)
    world = world_for([cut(len(stored) // 2), honour() if second == "honours-range" else ignore()], content=stored, compression="GZIP")

    got = _report_bytes(world, "save", tmp_path / "report.bin")

    assert got == DOCUMENT
    assert len(world.starts()) == 2
    assert 0 < world.starts()[1] <= len(stored) // 2


@pytest.mark.os_agnostic
def test_a_503_before_the_content_is_retried_and_the_content_type_comes_from_the_answer_that_arrived(world_for: Callable[..., World]) -> None:
    world = world_for([status(503)])

    with world.reports.download(REPORT_ID) as content:
        got = b"".join(content)

    assert (got, content.content_type) == (DOCUMENT, "text/plain")
    assert world.starts() == [0, 0]
    assert world.clock.sleeps == [0.5]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("code", [500, 502, 503, 504])
def test_each_server_error_the_storage_service_may_answer_is_retried(world_for: Callable[..., World], code: int) -> None:
    world = world_for([status(code)])

    assert b"".join(world.reports.chunks(REPORT_ID)) == DOCUMENT
    assert len(world.storage.requests) == 2


@pytest.mark.os_agnostic
def test_a_connection_closed_before_the_answer_is_retried(world_for: Callable[..., World]) -> None:
    world = world_for([hangup()])

    assert b"".join(world.reports.chunks(REPORT_ID)) == DOCUMENT
    assert len(world.storage.requests) == 2


@pytest.mark.os_agnostic
def test_a_download_that_runs_into_the_socket_timeout_is_retried(world_for: Callable[..., World]) -> None:
    world = world_for([silent()], settings=_settings(socket_timeout=0.3))

    started = time.perf_counter()
    assert b"".join(world.reports.chunks(REPORT_ID)) == DOCUMENT
    # The configured socket timeout ended the silent attempt, not a default of several seconds.
    assert time.perf_counter() - started < 3
    assert (len(world.storage.requests), world.clock.sleeps) == (2, [0.5])


@pytest.mark.os_agnostic
def test_an_upload_that_runs_into_the_socket_timeout_is_sent_again(world_for: Callable[..., World]) -> None:
    world = world_for([silent()], settings=_settings(socket_timeout=0.3))

    started = time.perf_counter()
    world.feeds.upload(DOCUMENT, content_type="application/octet-stream")

    assert time.perf_counter() - started < 3
    assert [put.body for put in _puts(world)] == [DOCUMENT, DOCUMENT]


@pytest.mark.os_agnostic
def test_a_200_shorter_than_what_was_already_read_is_refused(world_for: Callable[..., World]) -> None:
    def first_1000_bytes(content: bytes, _start: int) -> Reply:
        return Reply(body=content[:1000], content_type="text/plain")

    world = world_for([cut(150_000), first_1000_bytes])

    with pytest.raises(DocumentError, match=r"^the storage service answered a download from byte [0-9]+ with a shorter document$"):
        list(world.reports.chunks(REPORT_ID))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("code", [400, 404, 501])
def test_another_refusal_is_raised_at_once(world_for: Callable[..., World], code: int) -> None:
    world = world_for([status(code)])

    with pytest.raises(DocumentError) as caught:
        list(world.reports.chunks(REPORT_ID))

    assert caught.value.status == code
    assert (len(world.storage.requests), world.clock.sleeps) == (1, [])


@pytest.mark.os_agnostic
def test_retries_stop_at_max_retries_and_raise_the_last_failure(world_for: Callable[..., World]) -> None:
    world = world_for([status(503)] * 4, settings=_settings(max_retries=2))

    with pytest.raises(DocumentError) as caught:
        list(world.reports.chunks(REPORT_ID))

    assert caught.value.status == 503
    assert len(world.storage.requests) == 3
    assert world.clock.sleeps == [0.5, 1.0]


@pytest.mark.os_agnostic
def test_a_403_gets_one_fresh_url_without_waiting(world_for: Callable[..., World]) -> None:
    world = world_for([status(403)])

    assert b"".join(world.reports.chunks(REPORT_ID)) == DOCUMENT
    assert world.signatures() == ["sig1", "sig2"]
    assert len(world.document_calls()) == 2
    assert world.clock.sleeps == []


@pytest.mark.os_agnostic
def test_a_second_403_is_raised(world_for: Callable[..., World]) -> None:
    world = world_for([status(403), cut(140_000), status(403)])

    with pytest.raises(DocumentError) as caught:
        list(world.reports.chunks(REPORT_ID))

    assert caught.value.status == 403
    assert world.signatures() == ["sig1", "sig2", "sig2"]


@pytest.mark.os_agnostic
def test_the_fresh_url_after_a_403_uses_up_a_retry(world_for: Callable[..., World]) -> None:
    world = world_for([status(403), status(503)], settings=_settings(max_retries=1))

    with pytest.raises(DocumentError) as caught:
        list(world.reports.chunks(REPORT_ID))

    assert caught.value.status == 503
    assert (len(world.storage.requests), len(world.document_calls())) == (2, 2)


@pytest.mark.os_agnostic
def test_no_retry_at_all_with_max_retries_0_not_even_a_fresh_url_after_a_403(world_for: Callable[..., World]) -> None:
    world = world_for([status(403)], settings=_settings(max_retries=0))

    with pytest.raises(DocumentError):
        list(world.reports.chunks(REPORT_ID))

    assert (len(world.storage.requests), len(world.document_calls())) == (1, 1)


@pytest.mark.os_agnostic
def test_a_url_younger_than_the_reuse_limit_is_used_again_and_an_older_one_is_replaced(world_for: Callable[..., World]) -> None:
    # The first answer ends 238.5 seconds after the URL came; with the backoff of 0.5 the URL is
    # 239 seconds old at the retry and is used again. The second answer takes 1 second more and
    # the backoff 1.0: 241 seconds, so the third request goes to a fresh URL.
    world = world_for([cut(140_000), cut(140_000)], late={0: URL_REUSE_SECONDS - 1.5, 1: 1.0})

    assert b"".join(world.reports.chunks(REPORT_ID)) == DOCUMENT
    assert world.signatures() == ["sig1", "sig1", "sig2"]
    assert world.starts()[0] < world.starts()[1] < world.starts()[2]
    assert len(world.document_calls()) == 2


@pytest.mark.os_agnostic
def test_a_feed_result_download_continues_and_asks_get_feed_document_for_a_fresh_url(world_for: Callable[..., World], tmp_path: Path) -> None:
    stored = gzip.compress(DOCUMENT)
    world = world_for([cut(100_000)], content=stored, compression="GZIP", late={0: URL_REUSE_SECONDS})
    target = tmp_path / "result.bin"

    written = world.feeds.save_result(FEED_ID, target=target)

    assert (written, target.read_bytes()) == (len(DOCUMENT), DOCUMENT)
    assert world.document_calls() == [f"/feeds/2021-06-30/documents/{FEED_ID}"] * 2
    assert world.signatures() == ["sig1", "sig2"]


@pytest.mark.os_agnostic
def test_a_206_that_begins_at_another_byte_is_refused(world_for: Callable[..., World]) -> None:
    def elsewhere(content: bytes, _start: int) -> Reply:
        return Reply(status=206, body=content[10:], headers={"content-range": f"bytes 10-{len(content) - 1}/{len(content)}"})

    world = world_for([cut(100_000), elsewhere])

    with pytest.raises(DocumentError, match=r"answered a download from byte [0-9]+ with another range"):
        list(world.reports.chunks(REPORT_ID))


@pytest.mark.os_agnostic
def test_a_206_whose_start_is_too_long_to_be_a_byte_offset_is_refused_as_another_range(world_for: Callable[..., World]) -> None:
    # Python's int() refuses more than 4300 digits with a ValueError, which is not a DocumentError.
    def endless(content: bytes, _start: int) -> Reply:
        return Reply(status=206, body=content, headers={"content-range": f"bytes {'9' * 5000}-9/10"})

    world = world_for([cut(100_000), endless])

    with pytest.raises(DocumentError, match=r"answered a download from byte [0-9]+ with another range"):
        list(world.reports.chunks(REPORT_ID))


# Uploads.


def _feed_sources(tmp_path: Path) -> dict[str, Callable[[], tuple[Path | bytes | Iterable[bytes], int | None]]]:
    feed = tmp_path / "feed.bin"
    feed.write_bytes(DOCUMENT)
    return {
        "file": lambda: (feed, None),
        "bytes": lambda: (DOCUMENT, None),
        "spooled-iterable": lambda: ((DOCUMENT[start : start + 70_000] for start in range(0, len(DOCUMENT), 70_000)), None),
    }


def _puts(world: World) -> list[Recorded]:
    return [request for request in world.storage.requests if request.method == "PUT"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("source", ["file", "bytes", "spooled-iterable"])
@pytest.mark.parametrize("failure", ["503", "connection-closed"])
def test_an_upload_is_sent_again_whole_to_the_same_url(world_for: Callable[..., World], tmp_path: Path, source: str, failure: str) -> None:
    world = world_for([status(503) if failure == "503" else hangup()])
    content, size = _feed_sources(tmp_path)[source]()

    document_id = world.feeds.upload(content, content_type="application/octet-stream", size=size)

    assert document_id == FEED_ID
    assert [put.body for put in _puts(world)] == [DOCUMENT, DOCUMENT]
    assert world.signatures() == ["sig1", "sig1"]
    assert world.document_calls() == ["/feeds/2021-06-30/documents"]
    assert world.clock.sleeps == [0.5]


@pytest.mark.os_agnostic
def test_an_iterable_given_with_its_size_is_not_sent_again_and_the_error_names_the_feed_document(world_for: Callable[..., World]) -> None:
    world = world_for([status(503)])
    pieces = (DOCUMENT[start : start + 70_000] for start in range(0, len(DOCUMENT), 70_000))

    with pytest.raises(DocumentError) as caught:
        world.feeds.upload(pieces, content_type="application/octet-stream", size=len(DOCUMENT))

    assert str(caught.value) == (
        f"the upload of feed document {FEED_ID} failed (the storage service answered the upload with HTTP 503); "
        "an iterable given with size= is read once and cannot be sent again: call upload() again, which creates a new feed document"
    )
    assert (caught.value.status, len(_puts(world)), world.clock.sleeps) == (503, 1, [])


@pytest.mark.os_agnostic
def test_an_upload_stops_when_no_retry_is_left_and_names_the_feed_document(world_for: Callable[..., World]) -> None:
    world = world_for([status(503), status(503)], settings=_settings(max_retries=1))

    with pytest.raises(DocumentError, match=f"^the upload of feed document {FEED_ID} failed .*no retry is left of the 1 allowed") as caught:
        world.feeds.upload(DOCUMENT, content_type="application/octet-stream")

    assert isinstance(caught.value.__cause__, DocumentError)
    assert (len(_puts(world)), world.document_calls()) == (2, ["/feeds/2021-06-30/documents"])


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("late", "puts"), [(URL_REUSE_SECONDS - 0.6, 2), (URL_REUSE_SECONDS - 0.5, 1)], ids=["just-young-enough", "too-old"])
def test_an_upload_is_sent_again_only_while_its_url_is_younger_than_the_reuse_limit(world_for: Callable[..., World], late: float, puts: int) -> None:
    # The first PUT takes ``late`` seconds; the backoff before the retry adds 0.5.
    world = world_for([status(503)], late={0: late})

    if puts == 2:
        world.feeds.upload(DOCUMENT, content_type="application/octet-stream")
    else:
        with pytest.raises(DocumentError, match=f"feed document {FEED_ID} failed .*its URL would be older than 240 seconds"):
            world.feeds.upload(DOCUMENT, content_type="application/octet-stream")

    assert len(_puts(world)) == puts
    assert world.document_calls() == ["/feeds/2021-06-30/documents"]


@pytest.mark.os_agnostic
def test_a_refused_upload_is_not_sent_again_and_says_to_upload_again(world_for: Callable[..., World]) -> None:
    # S3 answers 403 to a URL that has expired, which can happen before URL_REUSE_SECONDS on the
    # library's clock when the machine was paused (time.monotonic does not count a suspend).
    world = world_for([status(403)])

    with pytest.raises(DocumentError) as caught:
        world.feeds.upload(DOCUMENT, content_type="application/octet-stream")

    assert str(caught.value) == (
        f"the upload of feed document {FEED_ID} failed (the storage service answered the upload with HTTP 403); "
        "the storage service refused the URL, as it does once the URL has expired: call upload() again, which creates a new feed document"
    )
    assert (caught.value.status, str(caught.value.__cause__)) == (403, "the storage service answered the upload with HTTP 403")
    assert (len(_puts(world)), world.clock.sleeps) == (1, [])


@pytest.mark.os_agnostic
def test_an_upload_refused_for_another_reason_raises_the_storage_answer(world_for: Callable[..., World]) -> None:
    world = world_for([status(400)])

    with pytest.raises(DocumentError, match=r"^the storage service answered the upload with HTTP 400$"):
        world.feeds.upload(DOCUMENT, content_type="application/octet-stream")

    assert len(_puts(world)) == 1


# The [amazon.documents] keys.


@pytest.mark.os_agnostic
def test_each_documents_key_reaches_the_retries(world_for: Callable[..., World]) -> None:
    # Backoff steps 2, min(3, 4), min(3, 8) seconds, of which the jitter-free half is waited.
    world = world_for([status(503)] * 5, settings=_settings(max_retries=3, backoff_base=2.0, backoff_cap=3.0))

    with pytest.raises(DocumentError):
        list(world.reports.chunks(REPORT_ID))

    assert len(world.storage.requests) == 4
    assert world.clock.sleeps == [1.0, 1.5, 1.5]


@pytest.mark.os_agnostic
def test_the_documents_keys_reach_the_policy() -> None:
    retry = create_document_policy(_settings(max_retries=7, backoff_base=0.25, backoff_cap=9.0)).retry

    assert (retry.max_retries, retry.backoff_base, retry.backoff_cap) == (7, 0.25, 9.0)


class _Counting:
    """A transfer of the caller's own around the library's: counts the downloads it passes on."""

    def __init__(self, inner: DocumentTransfer) -> None:
        self.inner = inner
        self.downloads = 0

    def upload(self, url: str, *, content_type: str, chunks: Iterable[bytes], size: int) -> None:
        self.inner.upload(url, content_type=content_type, chunks=chunks, size=size)

    def download(self, url: str, *, start: int = 0, on_content_type: Callable[[str | None], None] | None = None) -> Iterator[bytes]:
        self.downloads += 1
        return self.inner.download(url, start=start, on_content_type=on_content_type)


@pytest.mark.os_agnostic
def test_a_transfer_of_your_own_keeps_the_configured_retries_and_limits(world_for: Callable[..., World]) -> None:
    settings = _settings(max_retries=0, max_document_bytes=1024)
    world = world_for([status(503)], settings=settings)
    clock = world.clock
    with HttpxDocumentTransfer(timeout=5.0, loopback=True) as inner:
        counting = _Counting(inner)
        policy = create_document_policy(settings, overrides=TransportOverrides(clock=clock, jitter=lambda: 0.0))
        reports = ReportDocuments(reports=world.reports_client, transfer=counting, policy=policy)

        with pytest.raises(DocumentError, match="503"):
            list(reports.chunks(REPORT_ID))
        with reports.download(REPORT_ID) as content:
            limits = content.limits

    # max_retries 0: the 503 is raised after one request; the parse limit is the configured one.
    assert (counting.downloads, len(world.storage.requests), clock.sleeps) == (2, 2, [])
    assert limits.max_document_bytes == 1024


# The transfer adapter on its own: where a continued download begins.


@pytest.mark.os_agnostic
@pytest.mark.parametrize("answer", ["206", "200"])
@pytest.mark.parametrize("start", [1, 1000, 65_536, 70_000, len(DOCUMENT) - 1])
def test_the_transfer_hands_on_the_content_from_the_byte_asked_for(start: int, answer: str) -> None:
    step = honour() if answer == "206" else ignore()
    storage = FakeServer(lambda request: step(DOCUMENT, _start_of(request)))
    storage.start()
    try:
        with create_document_transfer(_settings(), overrides=TransportOverrides(endpoint=storage.url)) as transfer:
            got = b"".join(transfer.download(f"{storage.url}/doc", start=start))
    finally:
        storage.stop()

    assert got == DOCUMENT[start:]
    assert [request.headers.get("range") for request in storage.requests] == [f"bytes={start}-"]
