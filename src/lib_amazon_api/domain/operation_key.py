"""Which SP-API operation something is about: the one record of an operation's identity.

An operation is named by its generated package and Amazon's operationId. One model file can use
an operationId twice (shippingV2 ``linkCarrierAccount`` is a PUT at 80 requests per second and a
POST at 5), so a key may also name the HTTP method: the rate limiter keeps a bucket per method,
and a rate-limit override may target one. The list of restricted operations names no method.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

__all__ = ["OVERRIDE_METHODS", "OperationKey", "parse_operation_key"]

#: The HTTP methods a key may name, in the upper case the generated operations use.
OVERRIDE_METHODS = frozenset({"GET", "PUT", "POST", "DELETE", "PATCH"})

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
        method: The HTTP method in upper case, or None for the operation whatever its method.

    Raises:
        ValueError: ``api`` or ``operation_id`` is empty, or ``method`` is outside
            :data:`OVERRIDE_METHODS` (in upper case), the rule :func:`parse_operation_key`
            applies; the message names the key.

    Examples:
        >>> str(OperationKey(api="shipping_v2", operation_id="linkCarrierAccount", method="POST"))
        'shipping_v2.linkCarrierAccount.POST'
        >>> OperationKey(api="shipping_v2", operation_id="linkCarrierAccount", method="post")
        Traceback (most recent call last):
        ...
        ValueError: key 'shipping_v2.linkCarrierAccount.post' names the HTTP method 'post'; write one of DELETE, GET, PATCH, POST, PUT
    """

    api: str
    operation_id: str
    method: str | None = None

    def __post_init__(self) -> None:
        if not (self.api and self.operation_id):
            raise ValueError(f"an operation key needs an api and an operation id, got {self.api!r} and {self.operation_id!r}")
        if self.method is not None and self.method not in OVERRIDE_METHODS:
            raise ValueError(f"key {str(self)!r} names the HTTP method {self.method!r}; write one of {', '.join(sorted(OVERRIDE_METHODS))}")

    def __str__(self) -> str:
        """Return the key as the configuration spells it: ``<api>.<operationId>[.<METHOD>]``."""
        plain = f"{self.api}.{self.operation_id}"
        return plain if self.method is None else f"{plain}.{self.method}"

    def without_method(self) -> OperationKey:
        """Return the key of the operation whatever its method.

        Examples:
            >>> str(OperationKey(api="orders_v0", operation_id="getOrder", method="GET").without_method())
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
            (in upper case); the message names the key.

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
    # The method is checked by OperationKey itself, with the same message.
    return OperationKey(api=found["api"], operation_id=found["operation_id"], method=found["method"])
