"""RequestLimitError names the broken limit as a keyword and a bound a caller can branch on."""

from __future__ import annotations

import pytest

from lib_amazon_api.apis._runtime import Limits, check_limits
from lib_amazon_api.domain.errors import LimitKeyword, RequestLimitError
from lib_amazon_api.schemas import listings_feed_json


def _refusal(value: object, limits: Limits) -> RequestLimitError:
    with pytest.raises(RequestLimitError) as caught:
        check_limits(value, limits, operation="op", field="'value'")
    return caught.value


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("value", "limits", "keyword", "bound", "message_tail"),
    [
        pytest.param("abcdef", Limits(max_length=5), LimitKeyword.MAX_LENGTH, 5, "(maxLength 5 in the model)", id="maxLength"),
        pytest.param("", Limits(min_length=1), LimitKeyword.MIN_LENGTH, 1, "(minLength 1 in the model)", id="minLength"),
        pytest.param([1, 2], Limits(max_items=1), LimitKeyword.MAX_ITEMS, 1, "(maxItems 1 in the model)", id="maxItems"),
        pytest.param([], Limits(min_items=1), LimitKeyword.MIN_ITEMS, 1, "(minItems 1 in the model)", id="minItems"),
        pytest.param([], Limits(min_items=1, lengths_count_items=True), LimitKeyword.MIN_LENGTH, 1, "(minLength 1 in the model)", id="minLength-items"),
        pytest.param([1, 1], Limits(unique_items=True), LimitKeyword.UNIQUE_ITEMS, True, "(uniqueItems true in the model)", id="uniqueItems"),
        pytest.param("ab1", Limits(pattern="^[a-z]+$"), LimitKeyword.PATTERN, "^[a-z]+$", "(pattern ^[a-z]+$ in the model)", id="pattern"),
        pytest.param(0, Limits(minimum=0, exclusive_minimum=True), LimitKeyword.EXCLUSIVE_MINIMUM, 0, "(exclusiveMinimum 0 in the model)", id="exclusiveMinimum"),
        pytest.param(-1, Limits(minimum=0), LimitKeyword.MINIMUM, 0, "(minimum 0 in the model)", id="minimum"),
        pytest.param(5, Limits(maximum=5, exclusive_maximum=True), LimitKeyword.EXCLUSIVE_MAXIMUM, 5, "(exclusiveMaximum 5 in the model)", id="exclusiveMaximum"),
        pytest.param(6, Limits(maximum=5), LimitKeyword.MAXIMUM, 5, "(maximum 5 in the model)", id="maximum"),
        pytest.param(0.25, Limits(multiple_of=0.1), LimitKeyword.MULTIPLE_OF, 0.1, "(multipleOf 0.1 in the model)", id="multipleOf"),
        pytest.param({}, Limits(min_properties=1), LimitKeyword.MIN_PROPERTIES, 1, "(minProperties 1 in the model)", id="minProperties"),
        pytest.param([["abcdef"]], Limits(items=Limits(items=Limits(max_length=5))), LimitKeyword.MAX_LENGTH, 5, "(maxLength 5 in the model)", id="nested-item"),
    ],
)
def test_the_refusal_carries_the_keyword_and_the_bound_and_names_them_in_its_message(
    value: object, limits: Limits, keyword: LimitKeyword, bound: object, message_tail: str
) -> None:
    error = _refusal(value, limits)

    assert (error.keyword, error.bound) == (keyword, bound)
    assert type(error.bound) is type(bound)
    assert str(error).endswith(message_tail)


@pytest.mark.os_agnostic
def test_a_listings_feed_without_messages_is_refused_with_the_keyword_and_the_bound() -> None:
    with pytest.raises(RequestLimitError) as caught:
        list(listings_feed_json({"sellerId": "S", "version": "2.0"}, []))

    assert (caught.value.keyword, caught.value.bound) == (LimitKeyword.MIN_ITEMS, 1)
    assert str(caught.value).endswith("(minItems 1 in the model)")
