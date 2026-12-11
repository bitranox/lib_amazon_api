"""The runtime the generated clients share: parameter encoding, request building, decoding."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from enum import StrEnum

import pytest
from pydantic import TypeAdapter

from lib_amazon_api.apis._runtime import (
    RequestBuilder,
    RequestModel,
    ResponseModel,
    UnexpectedResponseError,
    check_params,
    decode_adapter,
    decode_model,
    encode_scalar,
)
from lib_amazon_api.application.operations import OperationSpec, RawResponse
from lib_amazon_api.domain.errors import ParameterValueError
from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource

SPEC = OperationSpec(
    api="test_api",
    operation_id="getThing",
    method="GET",
    path="/things/{thingId}/parts/{partId}",
    rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL),
)


class Shade(StrEnum):
    DARK = "dark"


class Part(ResponseModel):
    name: str
    count: int


class PartRequest(RequestModel):
    name: str
    note: str | None = None


def _answer(body: bytes) -> RawResponse:
    return RawResponse(status=200, headers={}, body=body)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("value", "text"),
    [
        (True, "true"),
        (False, "false"),
        (0, "0"),
        (1.5, "1.5"),
        (Shade.DARK, "dark"),
        (date(2026, 2, 3), "2026-02-03"),
        (datetime(2026, 2, 3, 4, 5, 6, tzinfo=UTC), "2026-02-03T04:05:06+00:00"),
        (datetime(2026, 2, 3, tzinfo=timezone(timedelta(hours=1))), "2026-02-03T00:00:00+01:00"),
        ("a b", "a b"),
    ],
)
def test_scalars_encode_as_the_api_expects(value: bool | float | str | date, text: str) -> None:
    assert encode_scalar(value) == text


@pytest.mark.os_agnostic
def test_a_naive_datetime_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone"):
        encode_scalar(datetime.fromisoformat("2026-02-03T00:00:00"))


@pytest.mark.os_agnostic
def test_the_builder_fills_every_place() -> None:
    builder = RequestBuilder(SPEC)
    builder.path("thingId", "a/b")
    builder.path("partId", 7)
    builder.query("flag", True)
    builder.query("skipped", None)
    builder.query_csv("ids", ["x", "y"])
    builder.query_multi("tags", [Shade.DARK, "light"])
    builder.query_multi("none", None)
    builder.query_csv("empty", None)
    builder.header("x-amzn-Trace", "t")
    builder.header("x-absent", None)
    builder.json_body(PartRequest(name="n"))

    request = builder.build()

    assert request.path == "/things/a%2Fb/parts/7"
    assert request.query == (("flag", "true"), ("ids", "x,y"), ("tags", "dark"), ("tags", "light"))
    assert request.headers == {"x-amzn-Trace": "t"}
    assert request.body == b'{"name":"n"}'
    assert request.spec is SPEC


@pytest.mark.os_agnostic
def test_a_string_in_place_of_a_list_is_refused() -> None:
    builder = RequestBuilder(SPEC)

    with pytest.raises(TypeError, match="sequence of values"):
        builder.query_csv("ids", "xy")
    with pytest.raises(TypeError, match="sequence of values"):
        builder.query_multi("ids", "xy")


@pytest.mark.os_agnostic
def test_a_csv_value_holding_a_comma_is_refused_and_an_empty_one_sent() -> None:
    builder = RequestBuilder(SPEC)

    with pytest.raises(ParameterValueError, match="'ids' values must not hold a comma, got '1,2'"):
        builder.query_csv("ids", ["x", "1,2"])
    builder.query_multi("ids", ["x", "1,2"])
    builder.query_csv("empty", [""])
    builder.path("thingId", "t")
    builder.path("partId", "p")

    assert builder.build().query == (("ids", "x"), ("ids", "1,2"), ("empty", ""))


@pytest.mark.os_agnostic
def test_an_unknown_path_parameter_is_refused() -> None:
    with pytest.raises(ValueError, match="no path parameter 'other'"):
        RequestBuilder(SPEC).path("other", "1")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", ["", ".", ".."], ids=["empty", "dot", "dot-dot"])
def test_a_path_value_that_would_name_another_resource_is_refused(value: str) -> None:
    with pytest.raises(ParameterValueError, match=r"^getThing: 'thingId' must not be empty, '\.' or '\.\.'"):
        RequestBuilder(SPEC).path("thingId", value)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", ["...", ".a", "a..b"])
def test_a_path_value_with_dots_inside_is_escaped_and_kept(value: str) -> None:
    builder = RequestBuilder(SPEC)
    builder.path("thingId", value)
    builder.path("partId", "p")

    assert builder.build().path == f"/things/{value}/parts/p"


@pytest.mark.os_agnostic
def test_an_unfilled_path_parameter_is_refused_at_build() -> None:
    builder = RequestBuilder(SPEC)
    builder.path("thingId", "1")

    with pytest.raises(ValueError, match="path parameter missing"):
        builder.build()


@pytest.mark.os_agnostic
def test_check_params_names_the_unknown_and_the_missing_keyword() -> None:
    allowed = frozenset({"a", "b"})

    with pytest.raises(TypeError, match="unexpected keyword argument 'c'"):
        check_params("m", {"a": 1, "c": 2}, allowed=allowed, required=frozenset({"a"}))
    with pytest.raises(TypeError, match="missing required keyword argument 'a'"):
        check_params("m", {"b": 1}, allowed=allowed, required=frozenset({"a"}))
    check_params("m", {"a": 1}, allowed=allowed, required=frozenset({"a"}))


@pytest.mark.os_agnostic
def test_a_matching_answer_decodes() -> None:
    assert decode_model(Part, _answer(b'{"name":"n","count":2}'), operation="getThing") == Part(name="n", count=2)
    assert decode_adapter(TypeAdapter(list[int]), _answer(b"[1,2]"), operation="getThing") == [1, 2]


@pytest.mark.os_agnostic
def test_a_mismatching_answer_is_refused_without_echoing_the_body() -> None:
    body = b'{"name":"secret-looking-value","count":"many","x":1}'

    with pytest.raises(UnexpectedResponseError) as caught:
        decode_model(Part, _answer(body), operation="getThing")

    assert "getThing answered with a body that does not match its model: count:" in str(caught.value)
    assert "secret-looking-value" not in str(caught.value)
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)


@pytest.mark.os_agnostic
def test_only_three_problems_are_named() -> None:
    with pytest.raises(UnexpectedResponseError, match=r"\(\+2 more\)") as caught:
        decode_adapter(TypeAdapter(list[int]), _answer(b'["a","b","c","d","e"]'), operation="op")

    assert len(caught.value.problems) == 5


@pytest.mark.os_agnostic
def test_an_answer_that_is_not_json_is_refused() -> None:
    with pytest.raises(UnexpectedResponseError, match="<body>"):
        decode_adapter(TypeAdapter(list[int]), _answer(b"<html>"), operation="op")


@pytest.mark.os_agnostic
def test_response_models_keep_extras_and_request_models_refuse_them() -> None:
    assert Part.model_validate({"name": "n", "count": 1, "new": True}).model_extra == {"new": True}
    with pytest.raises(ValueError, match="extra"):
        PartRequest.model_validate({"name": "n", "new": True})
