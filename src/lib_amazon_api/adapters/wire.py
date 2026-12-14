"""Boundary models for the JSON the adapters read: LWA answers, SP-API error bodies, cache entries.

Each is parsed once with :func:`parse_or_none`; a body that does not match is None, never an
exception, because every caller has a defined fallback (no error details, a cache miss).
"""

from __future__ import annotations

import re
from typing import TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, StrictFloat, StrictInt, TypeAdapter, ValidationError

from ..domain.credentials import MAX_TOKEN_LIFETIME

__all__ = [
    "CachedToken",
    "LwaAnswer",
    "SpApiErrorBody",
    "SpApiErrorEntry",
    "is_header_token",
    "parse_json_object",
    "parse_or_none",
]

_M = TypeVar("_M", bound=BaseModel)
_OBJECT = TypeAdapter(dict[str, JsonValue])

# What a token sent as the ``x-amz-access-token`` header value may hold: printable ASCII without
# the space. httpx2 refuses anything else only while sending, with a UnicodeEncodeError that is
# no library error; checked where a token enters, an unusable one is a refused answer instead
# (or, read from the shared cache, a miss).
_HEADER_TEXT = r"^[\x21-\x7e]+$"
_HEADER_TEXT_MATCH = re.compile(_HEADER_TEXT)


class _Tolerant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class LwaAnswer(_Tolerant):
    """A Login with Amazon token answer, success or refusal."""

    access_token: str | None = Field(default=None, pattern=_HEADER_TEXT)
    expires_in: StrictInt | StrictFloat | None = Field(default=None, gt=0, le=MAX_TOKEN_LIFETIME)
    error: str | None = None
    error_description: str | None = None


class SpApiErrorEntry(_Tolerant):
    """One entry of an SP-API ``errors`` list."""

    code: str = ""
    message: str = ""
    details: str | None = None


class SpApiErrorBody(_Tolerant):
    """An SP-API error answer: ``{"errors": [...]}``."""

    errors: list[SpApiErrorEntry] = Field(default_factory=list[SpApiErrorEntry])


class CachedToken(_Tolerant):
    """An access token as the token cache stores it."""

    access_token: str = Field(pattern=_HEADER_TEXT)
    expires_at: AwareDatetime
    #: Fetched because the token before it was refused: a refusal of this one is not renewed.
    renewed: bool = False


def is_header_token(text: str) -> bool:
    """Tell whether ``text`` can be sent as a token header value (printable ASCII, no space).

    Examples:
        >>> is_header_token("Atza|abc"), is_header_token("two words"), is_header_token("")
        (True, False, False)
    """
    return _HEADER_TEXT_MATCH.fullmatch(text) is not None


def parse_or_none(model: type[_M], *, body: bytes | str) -> _M | None:
    """Return ``body`` parsed as ``model``, or None when it is not JSON of that shape.

    Examples:
        >>> parse_or_none(SpApiErrorBody, body=b'{"errors": [{"code": "X", "message": "m"}]}').errors[0].code
        'X'
        >>> parse_or_none(SpApiErrorBody, body=b"<html>") is None
        True
    """
    try:
        return model.model_validate_json(body)
    except ValidationError:
        return None


def parse_json_object(body: bytes) -> dict[str, JsonValue] | None:
    """Return ``body`` as a JSON object, or None when it is not one.

    Examples:
        >>> parse_json_object(b'{"a": 1}'), parse_json_object(b"[1]")
        ({'a': 1}, None)
    """
    try:
        return _OBJECT.validate_json(body)
    except ValidationError:
        return None
