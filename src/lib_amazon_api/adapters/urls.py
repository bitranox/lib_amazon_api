"""Which URLs a request may go to: https anywhere, plain http only to this machine.

A token or a document then never travels in clear text to another host; tests point the
library at local servers on ``http://127.0.0.1``.
"""

from __future__ import annotations

import ipaddress
import urllib.parse

__all__ = ["HTTPS_OR_LOOPBACK_RULE", "is_http_loopback", "is_https_or_loopback"]

#: The rule :func:`is_https_or_loopback` checks, worded for a refusal (``"<what> " + rule``).
HTTPS_OR_LOOPBACK_RULE = "must be an https URL (http only for a loopback host)"

_LOOPBACK_NAMES = frozenset({"localhost"})


def _is_loopback_address(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_https_or_loopback(url: str) -> bool:
    """Return True for an ``https`` URL with a host, or an ``http`` URL to a loopback host.

    Args:
        url: The URL.

    Returns:
        Whether a request may be sent there.

    Examples:
        >>> is_https_or_loopback("https://sellingpartnerapi-eu.amazon.com")
        True
        >>> is_https_or_loopback("http://127.0.0.1:8000/x")
        True
        >>> is_https_or_loopback("http://example.com/x")
        False
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return True
    return is_http_loopback(url)


def is_http_loopback(url: str) -> bool:
    """Return True for an ``http`` URL to a loopback host.

    Args:
        url: The URL.

    Returns:
        Whether ``url`` is plain http to this machine.

    Examples:
        >>> is_http_loopback("http://localhost:8000/x")
        True
        >>> is_http_loopback("https://127.0.0.1/x")
        False
        >>> is_http_loopback("http://example.com/x")
        False
    """
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "http" and (host in _LOOPBACK_NAMES or _is_loopback_address(host))
