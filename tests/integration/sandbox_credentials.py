"""Where the integration tests find the sandbox application's credentials, and how they hide them.

Two sources, the first that is set wins:

1. ``LIB_AMAZON_API_TEST_CREDENTIALS_FILE``: the path of a ``key=value`` file (one pair per line,
   ``#`` starts a comment line) with ``client_id``, ``client_secret`` (or ``security_key``) and
   ``refresh_token`` (or ``token``, or ``auth_token``).
2. The library's own environment variables ``LIB_AMAZON_API___AMAZON__CLIENT_ID``,
   ``..._CLIENT_SECRET`` and ``..._REFRESH_TOKEN``.

The credentials are the same for every region; each test picks the sandbox host it calls.

Whatever the source, the tests call the sandbox hosts only: :func:`sandbox_section` always sets
``sandbox = true`` and switches Restricted Data Tokens off, because a sandbox call to a restricted
operation would request its token from the production host. The values never reach a test's
output: :func:`masked` replaces them, and anything shaped like an LWA token, in any text a test
prints or asserts on.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lib_amazon_api.domain import Region

__all__ = [
    "CREDENTIALS_FILE_VARIABLE",
    "AppCredentials",
    "find_credentials",
    "masked",
    "read_credentials_file",
    "sandbox_section",
]

#: The environment variable naming the credentials file.
CREDENTIALS_FILE_VARIABLE = "LIB_AMAZON_API_TEST_CREDENTIALS_FILE"
_ENV_PREFIX = "LIB_AMAZON_API___AMAZON__"
_ALIASES = {"security_key": "client_secret", "token": "refresh_token", "auth_token": "refresh_token"}
_TOKEN_SHAPES = re.compile(r"(?:Atza\||Atzr\||Atz\.sprdt\||amzn1\.oa2-cs\.v1\.)[^\s\"',;]*")
_URL_QUERY = re.compile(r"(https://[^\s\"'?]+)\?[^\s\"']*")


@dataclass(frozen=True, slots=True, repr=False)
class AppCredentials:
    """An application's LWA credentials (never printed: the repr shows no value).

    Attributes:
        client_id: The LWA client id.
        client_secret: The LWA client secret.
        refresh_token: The refresh token: for the sandbox from "Create Token" on the portal's Sandbox
            Testing page, for production from the seller's authorization of the application.
        source: Where they were read from, for a skip or failure message (a variable name, no value).
        seller_id: The seller id (merchant token) a ``seller_id`` line names; None without one.
    """

    client_id: str
    client_secret: str
    refresh_token: str
    source: str
    seller_id: str | None = None

    def __repr__(self) -> str:
        return f"AppCredentials(source={self.source!r})"


def _read_pairs(path: Path) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        key, separator, value = text.partition("=")
        if separator:
            name = key.strip().lower()
            pairs[_ALIASES.get(name, name)] = value.strip()
    return pairs


def _from_pairs(pairs: dict[str, str], source: str) -> AppCredentials | str:
    missing = [key for key in ("client_id", "client_secret", "refresh_token") if not pairs.get(key)]
    if missing:
        return f"{source} lacks {', '.join(missing)}"
    return AppCredentials(pairs["client_id"], pairs["client_secret"], pairs["refresh_token"], source, pairs.get("seller_id") or None)


def read_credentials_file(file_name: str, *, variable: str) -> AppCredentials | str:
    """Return the credentials in the ``key=value`` file ``file_name``, or why it cannot serve.

    Args:
        file_name: The path the environment variable ``variable`` holds.
        variable: That variable's name, for the reason and the credentials' ``source``.

    Returns:
        The credentials, or a sentence naming what is wrong (no value in it).
    """
    path = Path(file_name)
    if not path.is_file():
        return f"{variable} names no readable file"
    try:
        pairs = _read_pairs(path)
    except (OSError, UnicodeDecodeError) as exc:
        return f"{variable} names a file that cannot be read ({type(exc).__name__})"
    return _from_pairs(pairs, variable)


def find_credentials(environ: dict[str, str] | None = None) -> AppCredentials | str:
    """Return the sandbox credentials, or why none were found (a skip reason naming no value).

    Args:
        environ: The environment to read; ``os.environ`` when None.

    Returns:
        The credentials, or a sentence saying what is missing.
    """
    env = dict(os.environ) if environ is None else environ
    file_name = env.get(CREDENTIALS_FILE_VARIABLE, "").strip()
    if file_name:
        return read_credentials_file(file_name, variable=CREDENTIALS_FILE_VARIABLE)
    names = {"client_id": "CLIENT_ID", "client_secret": "CLIENT_SECRET", "refresh_token": "REFRESH_TOKEN"}
    pairs = {key: env.get(_ENV_PREFIX + name, "").strip() for key, name in names.items()}
    if not any(pairs.values()):
        return f"no sandbox credentials: set {CREDENTIALS_FILE_VARIABLE} or {_ENV_PREFIX}CLIENT_ID, CLIENT_SECRET and REFRESH_TOKEN"
    return _from_pairs(pairs, f"{_ENV_PREFIX}*")


def sandbox_section(credentials: AppCredentials, region: Region) -> dict[str, object]:
    """Return an ``[amazon]`` section that calls the sandbox host of ``region`` only.

    Restricted Data Tokens are off: with ``sandbox = true`` the library requests them from the
    region's production host, and these tests call no production host. The token cache is off, so
    no file outside the test run is written.
    """
    return {
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
        "refresh_token": credentials.refresh_token,
        "region": region.value,
        "sandbox": True,
        "application": "lib_amazon_api-integration-tests/1.0",
        "token_cache": {"enabled": False},
        "http": {"max_retries": 2, "request_timeout": 30.0, "call_timeout": 120.0},
        "restricted_data": {"enabled": False},
    }


def masked(text: str, credentials: AppCredentials | None = None) -> str:
    """Return ``text`` with every credential value, token-shaped word and URL query string hidden.

    Examples:
        >>> masked("token Atza|abc.def and https://bucket.example/doc?X-Amz-Signature=1 done")
        'token *** and https://bucket.example/doc?*** done'
    """
    if credentials is not None:
        for value in (credentials.client_secret, credentials.refresh_token, credentials.client_id):
            if value:
                text = text.replace(value, "***")
    text = _TOKEN_SHAPES.sub("***", text)
    return _URL_QUERY.sub(r"\1?***", text)
