"""Which SP-API operation something is about: the one record of an operation's identity.

An operation is named by its generated package and Amazon's operationId. One model file can use
an operationId twice (shippingV2 ``linkCarrierAccount`` is a PUT at 80 requests per second and a
POST at 5), so a key may also name the HTTP method: the rate limiter keeps a bucket per method,
and a rate-limit override may target one. The list of restricted operations names no method.

Every type that takes an HTTP method (an operation key, an operation, an HTTP request, a
restricted resource) checks it with :func:`check_http_method`: any :class:`~http.HTTPMethod`
member, never its text. Which methods a rate-limit override may name (:data:`OVERRIDE_METHODS`)
is a rule of the overrides, applied where they are read.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from http import HTTPMethod
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["OVERRIDE_METHODS", "OperationKey", "check_http_method", "check_override_method", "parse_operation_key"]

#: The HTTP methods a rate-limit override key may name: those the generated operations use.
OVERRIDE_METHODS = frozenset({HTTPMethod.GET, HTTPMethod.PUT, HTTPMethod.POST, HTTPMethod.DELETE, HTTPMethod.PATCH})

# The generated package, a dot, Amazon's operationId (orders_v0.getOrder), and optionally a dot
# and a word for the HTTP method, checked against OVERRIDE_METHODS on its own so the refusal can
# name it.
_KEY_TEXT = re.compile(r"(?P<api>[a-z][a-z0-9_]*)\.(?P<operation_id>[A-Za-z][A-Za-z0-9_]*)(?:\.(?P<method>[A-Za-z]+))?")


@dataclass(frozen=True, slots=True)
class OperationKey:
    """One generated operation, or one HTTP method of it.

    Attributes:
        api: The generated package name, for example ``orders_v0``.
        operation_id: Amazon's operation id.
        method: The HTTP method, or None for the operation whatever its method.

    Raises:
        ValueError: ``api`` or ``operation_id`` is empty.
        TypeError: ``method`` is a text instead of an :class:`~http.HTTPMethod`; the message
            names the key.

    Examples:
        >>> str(OperationKey(api="shipping_v2", operation_id="linkCarrierAccount", method=HTTPMethod.POST))
        'shipping_v2.linkCarrierAccount.POST'
        >>> str(OperationKey(api="shipping_v2", operation_id="linkCarrierAccount"))
        'shipping_v2.linkCarrierAccount'
    """

    api: str
    operation_id: str
    method: HTTPMethod | None = None

    def __post_init__(self) -> None:
        if not (self.api and self.operation_id):
            raise ValueError(f"an operation key needs an api and an operation id, got {self.api!r} and {self.operation_id!r}")
        if self.method is not None:
            check_http_method(self.method, what=f"key {str(self)!r}")

    def __str__(self) -> str:
        """Return the key as the configuration spells it: ``<api>.<operationId>[.<METHOD>]``."""
        plain = f"{self.api}.{self.operation_id}"
        return plain if self.method is None else f"{plain}.{self.method}"

    def without_method(self) -> OperationKey:
        """Return the key of the operation whatever its method.

        Examples:
            >>> str(OperationKey(api="orders_v0", operation_id="getOrder", method=HTTPMethod.GET).without_method())
            'orders_v0.getOrder'
        """
        return replace(self, method=None)


def parse_operation_key(text: str) -> OperationKey:
    """Read a key: ``<api>.<operationId>`` or ``<api>.<operationId>.<METHOD>``.

    Args:
        text: The key as the configuration spells it.

    Returns:
        The key.

    Raises:
        ValueError: ``text`` has neither form, or names a method outside :data:`OVERRIDE_METHODS`
            (written in upper case); the message names the key.

    Examples:
        >>> parse_operation_key("orders_v0.getOrder")
        OperationKey(api='orders_v0', operation_id='getOrder', method=None)
        >>> parse_operation_key("shipping_v2.linkCarrierAccount.post")
        Traceback (most recent call last):
        ...
        ValueError: key 'shipping_v2.linkCarrierAccount.post' names the HTTP method 'post'; write one of DELETE, GET, PATCH, POST, PUT
    """
    found = _KEY_TEXT.fullmatch(text)
    if found is None:
        raise ValueError(
            f"key {text!r} is not <api>.<operationId> or <api>.<operationId>.<METHOD>, for example orders_v0.getOrder or shipping_v2.linkCarrierAccount.POST"
        )
    method: str | None = found["method"]
    if method is None:
        return OperationKey(api=found["api"], operation_id=found["operation_id"])
    if method not in _BY_TEXT:
        raise _method_refused(text, method)
    return OperationKey(api=found["api"], operation_id=found["operation_id"], method=_BY_TEXT[method])


_BY_TEXT: Final[Mapping[str, HTTPMethod]] = MappingProxyType({method.value: method for method in OVERRIDE_METHODS})


def check_http_method(method: object, *, what: str) -> None:
    """Refuse an HTTP method that is not an :class:`~http.HTTPMethod` member.

    The fields are typed as ``HTTPMethod``, but a caller without a type checker can pass the text
    ``"GET"``, which equals the member, so nothing would fail where it was passed: the key it
    builds would never match a bucket or an override, and a sender would get text it cannot send.

    Args:
        method: The method as passed.
        what: What takes it, for the message (``key 'orders_v0.getOrder.GET'``, ``an HTTP request``).

    Raises:
        TypeError: ``method`` is not an :class:`~http.HTTPMethod`; the message says what to pass.

    Examples:
        >>> check_http_method(HTTPMethod.HEAD, what="an HTTP request")
        >>> check_http_method("GET", what="an HTTP request")
        Traceback (most recent call last):
        ...
        TypeError: an HTTP request: the method 'GET' is a str; pass an http.HTTPMethod, for example HTTPMethod.GET
    """
    if not isinstance(method, HTTPMethod):
        raise TypeError(f"{what}: the method {method!r} is a {type(method).__name__}; pass an http.HTTPMethod, for example HTTPMethod.GET")


def check_override_method(key: OperationKey) -> None:
    """Refuse a rate-limit override key naming a method no generated operation uses.

    Such a key could never match, so the override would be ignored without a word.
    :func:`parse_operation_key` applies the same rule to a key read from the configuration.

    Args:
        key: The override key.

    Raises:
        ValueError: The key's method is not one of :data:`OVERRIDE_METHODS`; the message names the key.

    Examples:
        >>> check_override_method(OperationKey(api="shipping_v2", operation_id="linkCarrierAccount", method=HTTPMethod.HEAD))
        Traceback (most recent call last):
        ...
        ValueError: key 'shipping_v2.linkCarrierAccount.HEAD' names the HTTP method 'HEAD'; write one of DELETE, GET, PATCH, POST, PUT
    """
    if key.method is not None and key.method not in OVERRIDE_METHODS:
        raise _method_refused(str(key), key.method.value)


def _method_refused(key: str, method: str) -> ValueError:
    return ValueError(f"key {key!r} names the HTTP method {method!r}; write one of {', '.join(sorted(OVERRIDE_METHODS))}")
