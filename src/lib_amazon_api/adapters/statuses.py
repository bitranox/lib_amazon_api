"""What an HTTP status says about a request: succeeded, failed on the server, or worth asking again."""

from __future__ import annotations

from http import HTTPStatus

__all__ = ["is_server_error", "is_success", "is_transient_refusal"]

_SUCCESS = range(200, 300)
_SERVER_ERROR = 500


def is_success(status: int) -> bool:
    """Return True for a 2xx status.

    Examples:
        >>> is_success(204), is_success(304)
        (True, False)
    """
    return status in _SUCCESS


def is_server_error(status: int) -> bool:
    """Return True for a 5xx status (or anything above), a failure on the server's side.

    Examples:
        >>> is_server_error(503), is_server_error(429)
        (True, False)
    """
    return status >= _SERVER_ERROR


def is_transient_refusal(status: int) -> bool:
    """Return True when the same token request may succeed when sent again: a 5xx or a 408.

    Neither says anything about the request itself, so a token request (Login with Amazon, the
    Tokens API) is sent again after one. An SP-API operation is retried after a 5xx only, and only
    when it is idempotent.

    Examples:
        >>> is_transient_refusal(408), is_transient_refusal(502), is_transient_refusal(400)
        (True, True, False)
    """
    return is_server_error(status) or status == HTTPStatus.REQUEST_TIMEOUT
