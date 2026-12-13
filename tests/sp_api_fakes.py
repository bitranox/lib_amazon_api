"""Local stand-ins for Amazon's servers and a fake clock, for the transport tests.

:class:`FakeServer` is a real HTTP server on a loopback port: the code under test talks to it
through its real sender, so nothing inside the library is patched. Each request is answered by
the next scripted :class:`Reply` (or by a callable that sees the request), and every request is
recorded.
"""

from __future__ import annotations

import gc
import threading
import urllib.parse
import warnings
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, TypeVar

from lib_amazon_api.adapters.rate_limiter import RateLimiter
from lib_amazon_api.composition import TransportOverrides
from lib_amazon_api.config import AmazonSettings

if TYPE_CHECKING:
    from collections.abc import Generator

__all__ = [
    "TEST_CLIENT_ID",
    "TEST_CLIENT_SECRET",
    "TEST_REFRESH_TOKEN",
    "Cut",
    "FakeClock",
    "FakeServer",
    "Hangup",
    "Recorded",
    "Reply",
    "Silent",
    "Trickle",
    "local_overrides",
    "make_settings",
    "running_server",
    "unclosed_sockets",
]

TEST_CLIENT_ID = "amzn1.application-oa2-client.test"
TEST_CLIENT_SECRET = "client-secret-for-tests"
TEST_REFRESH_TOKEN = "Atzr|refresh-token-for-tests"


class _Closeable(Protocol):
    def close(self) -> None: ...


_C = TypeVar("_C", bound=_Closeable)


@dataclass(frozen=True)
class Reply:
    """An answer: status, headers, body, and its ``content-type`` (None sends no such header)."""

    status: int = 200
    body: bytes = b"{}"
    headers: dict[str, str] = field(default_factory=dict[str, str])
    content_type: str | None = "application/json"


@dataclass(frozen=True)
class Silent:
    """Accept the request and never answer (until the server stops)."""


@dataclass(frozen=True)
class Hangup:
    """Read the request and close the connection without answering (a dropped pooled connection)."""


@dataclass(frozen=True)
class Trickle:
    """Answer 200 and then send the body one byte every ``interval`` seconds."""

    interval: float = 0.2
    length: int = 200


@dataclass(frozen=True)
class Cut:
    """Answer ``status`` announcing ``length`` body bytes, send only ``body``, and drop the connection."""

    body: bytes
    length: int
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict[str, str])


Behaviour = Reply | Silent | Trickle | Hangup | Cut
Script = Sequence[Behaviour] | Callable[["Recorded"], Behaviour]


@dataclass(frozen=True)
class Recorded:
    """One request the server received."""

    method: str
    path: str
    query: list[tuple[str, str]]
    headers: dict[str, str]
    body: bytes


class FakeServer:
    """A scripted HTTP server on 127.0.0.1."""

    def __init__(self, script: Script) -> None:
        self._script: list[Behaviour] | Callable[[Recorded], Behaviour] = script if callable(script) else list(script)
        self.requests: list[Recorded] = []
        self.stopping = threading.Event()
        self._owned: list[_Closeable] = []
        self._lock = threading.Lock()
        handler = _handler_for(self)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._server.daemon_threads = True
        self._server.block_on_close = False
        # A short poll interval makes stop() return in milliseconds instead of half a second.
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)

    @property
    def url(self) -> str:
        """The base URL, ``http://127.0.0.1:<port>``."""
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}"

    def next_behaviour(self, request: Recorded) -> Behaviour:
        """Record ``request`` and return how to answer it."""
        with self._lock:
            self.requests.append(request)
            if callable(self._script):
                return self._script(request)
            return self._script.pop(0) if self._script else Reply(status=599, body=b"script exhausted")

    def start(self) -> None:
        """Serve in a background thread."""
        self._thread.start()

    def owns(self, closeable: _C) -> _C:
        """Close ``closeable`` (a transport talking to this server) when the server stops; return it."""
        self._owned.append(closeable)
        return closeable

    def stop(self) -> None:
        """Close what it owns, stop serving and release every handler that is still waiting."""
        for closeable in reversed(self._owned):
            closeable.close()
        self.stopping.set()
        self._server.shutdown()
        self._server.server_close()


class _Handler(BaseHTTPRequestHandler):
    """Answers each request with the fake server's next behaviour."""

    protocol_version = "HTTP/1.1"
    fake: ClassVar[FakeServer]

    def _record(self) -> Recorded:
        parts = urllib.parse.urlsplit(self.path)
        length = int(self.headers.get("content-length") or 0)
        return Recorded(
            method=self.command,
            path=parts.path,
            query=urllib.parse.parse_qsl(parts.query, keep_blank_values=True),
            headers={name.lower(): value for name, value in self.headers.items()},
            body=self.rfile.read(length) if length else b"",
        )

    def serve(self) -> None:
        """Answer one request."""
        behaviour = self.fake.next_behaviour(self._record())
        if isinstance(behaviour, Silent):
            self.fake.stopping.wait(30)
        elif isinstance(behaviour, Hangup):
            self.close_connection = True
        elif isinstance(behaviour, Trickle):
            self._trickle(behaviour)
        elif isinstance(behaviour, Cut):
            self._cut(behaviour)
        else:
            self._reply(behaviour)

    def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
        """Keep the per-request log line off stderr, which CLI tests read."""

    def _reply(self, behaviour: Reply) -> None:
        self.send_response(behaviour.status)
        for name, value in behaviour.headers.items():
            self.send_header(name, value)
        if behaviour.content_type is not None:
            self.send_header("content-type", behaviour.content_type)
        self.send_header("content-length", str(len(behaviour.body)))
        self.end_headers()
        self.wfile.write(behaviour.body)

    def _cut(self, behaviour: Cut) -> None:
        self.send_response(behaviour.status)
        for name, value in behaviour.headers.items():
            self.send_header(name, value)
        self.send_header("content-length", str(behaviour.length))
        self.end_headers()
        self.wfile.write(behaviour.body)
        self.wfile.flush()
        self.close_connection = True

    def _trickle(self, behaviour: Trickle) -> None:
        self.send_response(200)
        self.send_header("content-length", str(behaviour.length))
        self.end_headers()
        for _ in range(behaviour.length):
            if self.fake.stopping.wait(behaviour.interval):
                return
            try:
                self.wfile.write(b" ")
                self.wfile.flush()
            except OSError:
                return


def _handler_for(server: FakeServer) -> type[BaseHTTPRequestHandler]:
    # The stdlib dispatches on do_<METHOD> attributes; one method serves every verb.
    verbs = {f"do_{verb}": _Handler.serve for verb in ("GET", "POST", "PUT", "DELETE")}
    return type("Handler", (_Handler,), {"fake": server, **verbs})


@contextmanager
def running_server(script: Script) -> Generator[FakeServer, None, None]:
    """Run a started server for the ``with`` block and stop it afterwards."""
    server = FakeServer(script)
    server.start()
    try:
        yield server
    finally:
        server.stop()


class FakeClock:
    """A clock that moves only when told to, or when the code under test sleeps."""

    def __init__(self, *, start: datetime | None = None) -> None:
        self._start = start or datetime(2026, 1, 1, tzinfo=UTC)
        self.elapsed = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """Seconds since the start."""
        return self.elapsed

    def now(self) -> datetime:
        """The start time plus the elapsed seconds."""
        return self._start + timedelta(seconds=self.elapsed)

    def sleep(self, seconds: float) -> None:
        """Record the sleep and move the clock instead of waiting."""
        self.sleeps.append(seconds)
        self.elapsed += max(0.0, seconds)

    def advance(self, seconds: float) -> None:
        """Move the clock without recording a sleep."""
        self.elapsed += seconds


def make_settings(**changes: Any) -> AmazonSettings:
    """Return valid settings for the EU region with no token cache and no retries, plus ``changes``.

    Args:
        **changes: Top-level settings that replace the defaults (a section is replaced whole).

    Returns:
        The validated settings.
    """
    base: dict[str, Any] = {
        "client_id": TEST_CLIENT_ID,
        "client_secret": TEST_CLIENT_SECRET,
        "refresh_token": TEST_REFRESH_TOKEN,
        "region": "EU",
        "token_cache": {"enabled": False},
        "http": {"request_timeout": 5.0, "lwa_timeout": 5.0, "max_retries": 0},
    }
    return AmazonSettings.model_validate(base | changes)


def local_overrides(sp: FakeServer, lwa: FakeServer, clock: FakeClock, **changes: Any) -> TransportOverrides:
    """Return overrides that send calls to ``sp`` and token requests to ``lwa``, timed by ``clock``.

    Args:
        sp: The server standing in for the SP-API endpoint.
        lwa: The server standing in for Login with Amazon (may be ``sp`` itself).
        clock: The fake clock the transport and its rate limiter read.
        **changes: Further override fields (``jitter``, ``limiter``, ``production_endpoint``).

    Returns:
        The overrides.
    """
    fields: dict[str, Any] = {"endpoint": sp.url, "lwa_url": lwa.url + "/auth/o2/token", "clock": clock, "limiter": RateLimiter(clock=clock)}
    return TransportOverrides(**(fields | changes))


def unclosed_sockets(use: Callable[[], None]) -> list[str]:
    """Run ``use``, collect garbage, and return the unclosed-socket warnings it left."""
    gc.collect()  # what earlier tests in this process left behind is not this test's
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        use()
        gc.collect()
    return [str(warning.message) for warning in caught if issubclass(warning.category, ResourceWarning)]
