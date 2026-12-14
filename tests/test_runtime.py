"""The runtime the generated clients share: parameter encoding, request building, decoding."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, date, datetime, timedelta, timezone
from enum import StrEnum
from http import HTTPMethod
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from lib_amazon_api.apis._runtime import (
    AmazonDatetime,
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
    method=HTTPMethod.GET,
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


class Estimate(ResponseModel):
    estimated_at: AmazonDatetime | None = None


_AMAZON_DATETIME: TypeAdapter[datetime] = TypeAdapter(AmazonDatetime)
_SRC = Path(__file__).resolve().parent.parent / "src"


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
    builder.path("thingId", value="a/b")
    builder.path("partId", value=7)
    builder.query("flag", value=True)
    builder.query("skipped", value=None)
    builder.query_csv("ids", values=["x", "y"])
    builder.query_multi("tags", values=[Shade.DARK, "light"])
    builder.query_multi("none", values=None)
    builder.query_csv("empty", values=None)
    builder.header("x-amzn-Trace", value="t")
    builder.header("x-absent", value=None)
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
        builder.query_csv("ids", values="xy")
    with pytest.raises(TypeError, match="sequence of values"):
        builder.query_multi("ids", values="xy")


@pytest.mark.os_agnostic
def test_a_csv_value_holding_a_comma_is_refused_and_an_empty_one_sent() -> None:
    builder = RequestBuilder(SPEC)

    with pytest.raises(ParameterValueError, match="'ids' values must not hold a comma, got '1,2'"):
        builder.query_csv("ids", values=["x", "1,2"])
    builder.query_multi("ids", values=["x", "1,2"])
    builder.query_csv("empty", values=[""])
    builder.path("thingId", value="t")
    builder.path("partId", value="p")

    assert builder.build().query == (("ids", "x"), ("ids", "1,2"), ("empty", ""))


@pytest.mark.os_agnostic
def test_an_unknown_path_parameter_is_refused() -> None:
    with pytest.raises(ValueError, match="no path parameter 'other'"):
        RequestBuilder(SPEC).path("other", value="1")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", ["", ".", ".."], ids=["empty", "dot", "dot-dot"])
def test_a_path_value_that_would_name_another_resource_is_refused(value: str) -> None:
    with pytest.raises(ParameterValueError, match=r"^getThing: 'thingId' must not be empty, '\.' or '\.\.'"):
        RequestBuilder(SPEC).path("thingId", value=value)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", ["...", ".a", "a..b"])
def test_a_path_value_with_dots_inside_is_escaped_and_kept(value: str) -> None:
    builder = RequestBuilder(SPEC)
    builder.path("thingId", value=value)
    builder.path("partId", value="p")

    assert builder.build().path == f"/things/{value}/parts/p"


@pytest.mark.os_agnostic
def test_an_unfilled_path_parameter_is_refused_at_build() -> None:
    builder = RequestBuilder(SPEC)
    builder.path("thingId", value="1")

    with pytest.raises(ValueError, match="path parameter missing"):
        builder.build()


@pytest.mark.os_agnostic
def test_check_params_names_the_unknown_and_the_missing_keyword() -> None:
    allowed = frozenset({"a", "b"})

    with pytest.raises(TypeError, match="unexpected keyword argument 'c'"):
        check_params("m", params={"a": 1, "c": 2}, allowed=allowed, required=frozenset({"a"}))
    with pytest.raises(TypeError, match="missing required keyword argument 'a'"):
        check_params("m", params={"b": 1}, allowed=allowed, required=frozenset({"a"}))
    check_params("m", params={"a": 1}, allowed=allowed, required=frozenset({"a"}))


@pytest.mark.os_agnostic
def test_a_matching_answer_decodes() -> None:
    assert decode_model(Part, response=_answer(b'{"name":"n","count":2}'), operation="getThing") == Part(name="n", count=2)
    assert decode_adapter(TypeAdapter(list[int]), response=_answer(b"[1,2]"), operation="getThing") == [1, 2]


@pytest.mark.os_agnostic
def test_a_mismatching_answer_is_refused_without_echoing_the_body() -> None:
    body = b'{"name":"secret-looking-value","count":"many","x":1}'

    with pytest.raises(UnexpectedResponseError) as caught:
        decode_model(Part, response=_answer(body), operation="getThing")

    assert "getThing answered with a body that does not match its model: count:" in str(caught.value)
    assert "secret-looking-value" not in str(caught.value)
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)


@pytest.mark.os_agnostic
def test_only_three_problems_are_named() -> None:
    with pytest.raises(UnexpectedResponseError, match=r"\(\+2 more\)") as caught:
        decode_adapter(TypeAdapter(list[int]), response=_answer(b'["a","b","c","d","e"]'), operation="op")

    assert len(caught.value.problems) == 5


@pytest.mark.os_agnostic
def test_an_answer_that_is_not_json_is_refused() -> None:
    with pytest.raises(UnexpectedResponseError, match="<body>"):
        decode_adapter(TypeAdapter(list[int]), response=_answer(b"<html>"), operation="op")


@pytest.mark.os_agnostic
def test_response_models_keep_extras_and_request_models_refuse_them() -> None:
    assert Part.model_validate({"name": "n", "count": 1, "new": True}).model_extra == {"new": True}
    with pytest.raises(ValueError, match="extra"):
        PartRequest.model_validate({"name": "n", "new": True})


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("text", "moment"),
    [
        ("Mon Oct 28 18:49:32 UTC 2019", datetime(2019, 10, 28, 18, 49, 32, tzinfo=UTC)),
        ("Tue Oct 08 07:05:09 UTC 2019", datetime(2019, 10, 8, 7, 5, 9, tzinfo=UTC)),
        ("Tue Oct  8 07:05:09 UTC 2019", datetime(2019, 10, 8, 7, 5, 9, tzinfo=UTC)),
        ("Tue Oct 8 07:05:09 UTC 2019", datetime(2019, 10, 8, 7, 5, 9, tzinfo=UTC)),
        ("Thu Feb 29 23:59:59 UTC 2024", datetime(2024, 2, 29, 23, 59, 59, tzinfo=UTC)),
        ("Sat Jan 01 00:00:00 UTC 2000", datetime(2000, 1, 1, tzinfo=UTC)),
        ("2019-10-28T18:49:32Z", datetime(2019, 10, 28, 18, 49, 32, tzinfo=UTC)),
    ],
    ids=["amazon", "two-digit-day", "space-padded-day", "one-space-day", "leap-day", "year-start", "iso"],
)
def test_a_response_datetime_reads_iso_and_amazons_form_as_the_same_utc_instant(text: str, moment: datetime) -> None:
    decoded = _AMAZON_DATETIME.validate_json(f'"{text}"')

    assert decoded == moment
    assert decoded.utcoffset() == timedelta(0)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "text",
    [
        "Tue Oct 28 18:49:32 UTC 2019",
        "Fri Feb 30 00:00:00 UTC 2024",
        "Mon Oct 28 24:00:00 UTC 2019",
        "Mon Oct 28 18:49:60 UTC 2019",
        "Mon Oct 28 18:49:32 GMT 2019",
        "Mon Oct 28 18:49:32 CET 2019",
        " Mon Oct 28 18:49:32 UTC 2019",
        "Mon Oct 28 18:49:32 UTC 2019 ",
        "Mon Oct  28 18:49:32 UTC 2019",
        "mon oct 28 18:49:32 utc 2019",
        "Mo Okt 28 18:49:32 UTC 2019",
        "Mon Oct 28 18:49:32 UTC 19",
        "2024-02-30T00:00:00Z",
    ],
    ids=[
        "weekday-contradicts-date",
        "february-30",
        "hour-24",
        "second-60",
        "gmt",
        "cet",
        "leading-space",
        "trailing-space",
        "two-spaces-before-two-digits",
        "lower-case",
        "german-names",
        "two-digit-year",
        "iso-impossible-date",
    ],
)
def test_a_response_datetime_refuses_every_other_text(text: str) -> None:
    with pytest.raises(ValidationError):
        _AMAZON_DATETIME.validate_json(f'"{text}"')


@pytest.mark.os_agnostic
def test_a_response_datetime_in_amazons_form_dumps_as_iso() -> None:
    estimate = Estimate.model_validate_json(b'{"estimated_at": "Mon Oct 28 18:49:32 UTC 2019"}')

    assert estimate.model_dump_json() == '{"estimated_at":"2019-10-28T18:49:32Z"}'


@pytest.mark.os_agnostic
def test_a_contradicting_amazon_date_fails_the_answer_without_echoing_it() -> None:
    with pytest.raises(UnexpectedResponseError) as caught:
        decode_model(Estimate, response=_answer(b'{"estimated_at": "Tue Oct 28 18:49:32 UTC 2019"}'), operation="getEstimate")

    reason = "a date-time in Amazon's 'Mon Oct 28 18:49:32 UTC 2019' form whose weekday contradicts its date"
    assert caught.value.problems == (f"estimated_at: Value error, {reason}",)
    assert "Tue" not in str(caught.value)


@pytest.mark.os_agnostic
def test_amazons_english_names_are_read_under_a_german_locale() -> None:
    # The child imports the tree under test, not whatever copy the venv's install points at.
    tree = os.pathsep.join([str(_SRC), os.environ.get("PYTHONPATH", "")])
    finished = subprocess.run(
        [sys.executable, "-m", "german_locale_probe"],
        cwd=Path(__file__).parent,
        env={**os.environ, "PYTHONPATH": tree},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )

    assert finished.returncode == 0, finished.stderr
    if finished.stdout.strip() == "NO-GERMAN-LOCALE":
        pytest.skip("no German locale is installed on this machine")
    month, moment = finished.stdout.split()
    assert month != "Oct"
    assert moment == "2019-10-28T18:49:32+00:00"
