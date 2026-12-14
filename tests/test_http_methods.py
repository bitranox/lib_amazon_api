"""One rule for an HTTP method wherever the library takes one: an http.HTTPMethod member, never text.

The text "GET" equals the member, so without a check it would be kept as a str and fail later and
elsewhere (a key that never matches a bucket, a sender that cannot send it). Which methods a
rate-limit override may name is a rule of the overrides only (tests/test_rate_limit_settings.py).
"""

from __future__ import annotations

from http import HTTPMethod
from typing import TYPE_CHECKING, Any

import pytest

from lib_amazon_api.application.operations import HttpRequest, OperationSpec
from lib_amazon_api.domain import OperationKey, parse_operation_key
from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource
from lib_amazon_api.domain.restricted import RestrictedResource

if TYPE_CHECKING:
    from collections.abc import Callable

_RATE = RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL)
_TEXT: Any = "GET"


def _spec(method: HTTPMethod) -> OperationSpec:
    return OperationSpec(api="test_api", operation_id="headThing", method=method, path="/things", rate_limit=_RATE)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("build", "what"),
    [
        (lambda: _spec(_TEXT), "operation 'test_api.headThing'"),
        (lambda: HttpRequest(method=_TEXT, url="https://sp.example/things"), "an HTTP request"),
        (lambda: RestrictedResource(method=_TEXT, path="/orders/v0/orders"), "a restricted resource"),
        (lambda: OperationKey(api="orders_v0", operation_id="getOrder", method=_TEXT), "key 'orders_v0.getOrder.GET'"),
    ],
    ids=["OperationSpec", "HttpRequest", "RestrictedResource", "OperationKey"],
)
def test_a_method_given_as_text_is_refused_wherever_one_is_taken(build: Callable[[], object], what: str) -> None:
    with pytest.raises(TypeError, match=rf"^{what}: the method 'GET' is a str; pass an http.HTTPMethod, for example HTTPMethod.GET$"):
        build()


@pytest.mark.os_agnostic
@pytest.mark.parametrize("method", list(HTTPMethod))
def test_every_operation_that_builds_has_a_key(method: HTTPMethod) -> None:
    key = _spec(method).key

    assert str(key) == f"test_api.headThing.{method}"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("method", [HTTPMethod.HEAD, HTTPMethod.OPTIONS, HTTPMethod.CONNECT])
def test_the_configuration_refuses_an_override_method_no_operation_uses(method: HTTPMethod) -> None:
    with pytest.raises(ValueError, match=rf"names the HTTP method '{method}'; write one of DELETE, GET, PATCH, POST, PUT$"):
        parse_operation_key(f"orders_v0.getOrder.{method}")
