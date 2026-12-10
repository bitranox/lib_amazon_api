"""Typed access to a parsed Swagger document, and the refusal the generator raises.

``json.loads`` returns untyped values; every read of the model goes through these helpers, which
check the shape and name the JSON pointer of anything unexpected. The generator refuses a
construct it does not handle instead of dropping it: an unknown keyword, an unexpected shape or
an unsupported media type raises :class:`UnhandledConstructError` with the location, never a silent default.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

__all__ = [
    "JsonMap",
    "UnhandledConstructError",
    "as_list",
    "as_map",
    "check_keys",
    "get_bool",
    "get_list",
    "get_map",
    "get_str",
    "opt_map",
    "opt_str",
]

#: A JSON object as the generator reads it.
JsonMap = Mapping[str, object]


class UnhandledConstructError(Exception):
    """The model holds a construct the generator does not handle.

    Attributes:
        where: The JSON pointer (file and path) of the construct.
        reason: What is not handled.
    """

    def __init__(self, where: str, reason: str) -> None:
        super().__init__(f"{where}: {reason}")
        self.where = where
        self.reason = reason


def as_map(value: object, where: str) -> JsonMap:
    """Return ``value`` as a JSON object, or refuse.

    Args:
        value: A parsed JSON value.
        where: Its JSON pointer.

    Returns:
        The object.

    Raises:
        UnhandledConstructError: ``value`` is not an object.
    """
    if not isinstance(value, dict):
        raise UnhandledConstructError(where, f"expected an object, found {type(value).__name__}")
    return cast("JsonMap", value)


def as_list(value: object, where: str) -> list[object]:
    """Return ``value`` as a JSON array, or refuse.

    Args:
        value: A parsed JSON value.
        where: Its JSON pointer.

    Returns:
        The array.

    Raises:
        UnhandledConstructError: ``value`` is not an array.
    """
    if not isinstance(value, list):
        raise UnhandledConstructError(where, f"expected an array, found {type(value).__name__}")
    return cast("list[object]", value)


def get_map(node: JsonMap, key: str, where: str) -> JsonMap:
    """Return the required object under ``key``."""
    if key not in node:
        raise UnhandledConstructError(where, f"missing {key!r}")
    return as_map(node[key], f"{where}/{key}")


def opt_map(node: JsonMap, key: str, where: str) -> JsonMap | None:
    """Return the object under ``key``, or None when the key is absent."""
    return as_map(node[key], f"{where}/{key}") if key in node else None


def get_list(node: JsonMap, key: str, where: str) -> list[object]:
    """Return the array under ``key``; an absent key reads as an empty array."""
    return as_list(node[key], f"{where}/{key}") if key in node else []


def get_str(node: JsonMap, key: str, where: str) -> str:
    """Return the required string under ``key``."""
    value = opt_str(node, key, where)
    if value is None:
        raise UnhandledConstructError(where, f"missing {key!r}")
    return value


def opt_str(node: JsonMap, key: str, where: str) -> str | None:
    """Return the string under ``key``, or None when the key is absent."""
    if key not in node:
        return None
    value = node[key]
    if not isinstance(value, str):
        raise UnhandledConstructError(f"{where}/{key}", f"expected a string, found {type(value).__name__}")
    return value


def get_bool(node: JsonMap, key: str, where: str) -> bool:
    """Return the boolean under ``key``; an absent key reads as False."""
    if key not in node:
        return False
    value = node[key]
    if not isinstance(value, bool):
        raise UnhandledConstructError(f"{where}/{key}", f"expected a boolean, found {type(value).__name__}")
    return value


def check_keys(node: JsonMap, allowed: frozenset[str], where: str) -> None:
    """Refuse any key the generator does not know how to treat.

    Args:
        node: The object.
        allowed: Keys that are handled or deliberately ignored.
        where: Its JSON pointer.

    Raises:
        UnhandledConstructError: A key outside ``allowed``.
    """
    unknown = sorted(set(node) - allowed)
    if unknown:
        raise UnhandledConstructError(where, f"unhandled keyword(s) {', '.join(unknown)}")
