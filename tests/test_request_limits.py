"""The runtime checks the limits Amazon's models declare on requests, before anything is sent, and never on answers.

Item counts, string lengths, number ranges (exclusive bounds included) and patterns are checked on
path, query and header parameters and on every field of a request body, request-only model or
shared one. A breach is a :class:`RequestLimitError` naming the operation, the parameter or
field and the limit, never the value. An answer outside the same limits still decodes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

import pytest

from lib_amazon_api.apis._runtime import Limits, RequestBuilder, RequestModel, ResponseModel, check_limits, decode_model
from lib_amazon_api.application.operations import OperationSpec, RawResponse
from lib_amazon_api.domain.errors import ParameterValueError, RequestLimitError
from lib_amazon_api.domain.rate_limit import RateLimitSpec, RateSource

if TYPE_CHECKING:
    from collections.abc import Mapping

SPEC = OperationSpec(
    api="test_api",
    operation_id="putThing",
    method="PUT",
    path="/things/{thingId}/{rest}",
    rate_limit=RateLimitSpec(rate=1.0, burst=1, source=RateSource.MODEL),
)


class Label(ResponseModel):
    """A model requests and answers share."""

    limits_in_requests__: ClassVar[Mapping[str, Limits]] = {"text": Limits(max_length=3)}
    required_in_requests__: ClassVar[frozenset[str]] = frozenset({"text"})

    text: str | None = None


class Box(RequestModel):
    """A model only requests carry."""

    limits_in_requests__: ClassVar[Mapping[str, Limits]] = {"labels": Limits(min_items=1, max_items=2), "weight": Limits(minimum=0, exclusive_minimum=True)}

    labels: list[Label]
    weight: float


def _refusal(value: object, limits: Limits) -> str | None:
    try:
        check_limits(value, limits, operation="putThing", field="'x'")
    except RequestLimitError as exc:
        return str(exc)
    return None


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("value", "limits", "refusal"),
    [
        (["a"], Limits(min_items=1), None),
        ([], Limits(min_items=1), "putThing: 'x' must hold at least 1 item (minItems 1 in the model)"),
        (["a", "b"], Limits(max_items=2), None),
        (("a", "b", "c"), Limits(max_items=2), "putThing: 'x' must hold at most 2 items (maxItems 2 in the model)"),
        ("ab", Limits(min_length=2), None),
        ("a", Limits(min_length=2), "putThing: 'x' must be at least 2 characters long (minLength 2 in the model)"),
        ("abc", Limits(max_length=3), None),
        ("abcd", Limits(max_length=3), "putThing: 'x' must be at most 3 characters long (maxLength 3 in the model)"),
        (1, Limits(minimum=1), None),
        (0, Limits(minimum=1), "putThing: 'x' must be at least 1 (minimum 1 in the model)"),
        (0.5, Limits(minimum=0, exclusive_minimum=True), None),
        (0, Limits(minimum=0, exclusive_minimum=True), "putThing: 'x' must be more than 0 (exclusiveMinimum 0 in the model)"),
        (20, Limits(maximum=20), None),
        (21, Limits(maximum=20), "putThing: 'x' must be at most 20 (maximum 20 in the model)"),
        (9.5, Limits(maximum=10, exclusive_maximum=True), None),
        (10, Limits(maximum=10, exclusive_maximum=True), "putThing: 'x' must be less than 10 (exclusiveMaximum 10 in the model)"),
        ("x-12-y", Limits(pattern="[0-9]{2}"), None),
        ("x-1-y", Limits(pattern="[0-9]{2}"), "putThing: 'x' must match the pattern '[0-9]{2}' (pattern [0-9]{2} in the model)"),
        (["ok", "toolong"], Limits(items=Limits(max_length=3)), "putThing: 'x'[1] must be at most 3 characters long (maxLength 3 in the model)"),
    ],
)
def test_each_limit_admits_its_bound_and_refuses_one_step_past_it(value: object, limits: Limits, refusal: str | None) -> None:
    assert _refusal(value, limits) == refusal


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("value", "limits"),
    [(True, Limits(maximum=0)), ("abcdef", Limits(max_items=1)), (["a", "b"], Limits(max_length=1)), (5, Limits(pattern="^x$")), (None, Limits(min_length=1))],
    ids=["bool-is-no-number", "string-has-no-items", "list-has-no-length", "number-has-no-pattern", "none-is-not-sent"],
)
def test_a_keyword_checks_only_the_kind_of_value_it_applies_to(value: object, limits: Limits) -> None:
    assert _refusal(value, limits) is None


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("value", "limits", "admitted"),
    [
        ("AFTN" + chr(0x0661) + chr(0x0662), Limits(pattern=r"^AFTN\d+$"), True),
        ("Gr" + chr(0xFC) + "n_1", Limits(pattern=r"^[\p{L}\p{N}\s_-]+$"), True),
        ("ABC\n", Limits(pattern="^[A-Z]+$"), False),
        (chr(0x1F600) + "e" + chr(0x301), Limits(max_length=3), True),
        (chr(0x1F600) + "e" + chr(0x301), Limits(max_length=2), False),
    ],
    ids=["unicode-digit", "unicode-letter-class", "dollar-only-at-the-end", "three-code-points-fit-three", "three-code-points-exceed-two"],
)
def test_patterns_run_with_rust_regex_semantics_and_lengths_count_code_points(value: str, limits: Limits, admitted: bool) -> None:
    assert (_refusal(value, limits) is None) is admitted


@pytest.mark.os_agnostic
def test_the_refusal_never_echoes_the_value() -> None:
    secret = "Atzr|IwEBIexample-refresh-token"

    with pytest.raises(RequestLimitError) as caught:
        check_limits(secret, Limits(max_length=10, pattern="^[a-z]+$"), operation="putThing", field="'token'")

    assert secret not in str(caught.value)
    assert (caught.value.operation, caught.value.field, caught.value.limit) == ("putThing", "'token'", "maxLength 10")
    assert isinstance(caught.value, ParameterValueError)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("place", "message"),
    [
        ("path", "putThing: 'thingId' must be at most 3 characters long (maxLength 3 in the model)"),
        ("greedy_path", "putThing: 'rest' must match the pattern '^[a-z/]+$' (pattern ^[a-z/]+$ in the model)"),
        ("query", "putThing: 'pageSize' must be at most 20 (maximum 20 in the model)"),
        ("query_csv", "putThing: 'ids' must hold at most 2 items (maxItems 2 in the model)"),
        ("query_multi", "putThing: 'tags'[0] must be at least 2 characters long (minLength 2 in the model)"),
        ("header", "putThing: 'x-amzn-Trace' must match the pattern '^T-' (pattern ^T- in the model)"),
    ],
)
def test_every_parameter_place_refuses_a_value_outside_its_limits(place: str, message: str) -> None:
    builder = RequestBuilder(SPEC)
    calls = {
        "path": lambda: builder.path("thingId", "abcd", limits=Limits(max_length=3)),
        "greedy_path": lambda: builder.greedy_path("rest", "a/B", limits=Limits(pattern="^[a-z/]+$")),
        "query": lambda: builder.query("pageSize", 21, limits=Limits(maximum=20)),
        "query_csv": lambda: builder.query_csv("ids", ["a", "b", "c"], limits=Limits(max_items=2)),
        "query_multi": lambda: builder.query_multi("tags", ["a"], limits=Limits(items=Limits(min_length=2))),
        "header": lambda: builder.header("x-amzn-Trace", "X-1", limits=Limits(pattern="^T-")),
    }

    with pytest.raises(RequestLimitError) as caught:
        calls[place]()

    assert str(caught.value) == message


@pytest.mark.os_agnostic
def test_values_inside_their_limits_are_sent_and_a_csv_limit_counts_values_not_characters() -> None:
    builder = RequestBuilder(SPEC)
    builder.path("thingId", "abc", limits=Limits(max_length=3))
    builder.greedy_path("rest", "a/b", limits=Limits(pattern="^[a-z/]+$"))
    builder.query("pageSize", 20, limits=Limits(maximum=20))
    builder.query_csv("ids", ["aaaaaaaa", "bbbbbbbb"], limits=Limits(max_items=2))
    builder.query_multi("tags", ["ab"], limits=Limits(items=Limits(min_length=2)))
    builder.header("x-amzn-Trace", "T-1", limits=Limits(pattern="^T-"))

    request = builder.build()

    assert request.path == "/things/abc/a/b"
    assert request.query == (("pageSize", "20"), ("ids", "aaaaaaaa,bbbbbbbb"), ("tags", "ab"))
    assert request.headers == {"x-amzn-Trace": "T-1"}


@pytest.mark.os_agnostic
def test_a_refusal_the_builder_made_before_limits_existed_keeps_its_message() -> None:
    builder = RequestBuilder(SPEC)

    with pytest.raises(ParameterValueError, match=r"must not be empty, '\.' or '\.\.'") as path_refusal:
        builder.path("thingId", "", limits=Limits(min_length=1))
    with pytest.raises(ParameterValueError, match="values must not hold a comma") as csv_refusal:
        builder.query_csv("ids", ["1,2", "3", "4"], limits=Limits(max_items=2))

    assert not isinstance(path_refusal.value, RequestLimitError)
    assert not isinstance(csv_refusal.value, RequestLimitError)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("body", "limits", "message"),
    [
        (Box(labels=[], weight=1), None, "putThing: Box.labels must hold at least 1 item (minItems 1 in the model)"),
        (Box(labels=[Label(text="a")], weight=0), None, "putThing: Box.weight must be more than 0 (exclusiveMinimum 0 in the model)"),
        (
            Box(labels=[Label(text="a"), Label(text="long")], weight=1),
            None,
            "putThing: Label.text must be at most 3 characters long (maxLength 3 in the model)",
        ),
        ([Label(text="a"), Label(text="b")], Limits(max_items=1), "putThing: body must hold at most 1 item (maxItems 1 in the model)"),
    ],
    ids=["request-only-model", "exclusive-minimum", "shared-model-at-depth", "the-body-itself"],
)
def test_a_body_outside_its_limits_is_refused_naming_model_and_field(body: object, limits: Limits | None, message: str) -> None:
    builder = RequestBuilder(SPEC)

    with pytest.raises(RequestLimitError) as caught:
        builder.json_body(body, limits=limits)

    assert str(caught.value) == message


@pytest.mark.os_agnostic
def test_a_body_that_breaks_a_shared_model_rule_too_is_refused_for_that_rule_as_before() -> None:
    # The limit breach comes first in the walk; the missing required field still decides the refusal.
    body = Box(labels=[Label(text="long"), Label()], weight=1)

    with pytest.raises((TypeError, RequestLimitError)) as caught:
        RequestBuilder(SPEC).json_body(body)

    assert (type(caught.value), str(caught.value)) == (TypeError, "Label.text is required in a request body")


@pytest.mark.os_agnostic
def test_an_answer_outside_the_limits_a_request_is_held_to_still_decodes() -> None:
    answer_body = RawResponse(status=200, headers={}, body=b'{"text": "far longer than three"}')

    label = decode_model(Label, answer_body, operation="getThing")

    assert label.text == "far longer than three"
