"""Amazon's decimal amounts (``BigDecimal``) are read as decimals, digit for digit, and written exactly or refused."""

from __future__ import annotations

from decimal import Decimal

import pydantic_core
import pytest

from lib_amazon_api.apis._runtime import check_request_body
from lib_amazon_api.apis.finances_v0 import FinancesV0Client
from lib_amazon_api.apis.seller_wallet_2024_03_01.models import Currency
from lib_amazon_api.application.operations import OperationRequest, RawResponse
from lib_amazon_api.domain.errors import ParameterValueError, UnexpectedResponseError

# 22 significant digits: a float keeps about 16 of them.
_LONG = "1234567890123.456789012"


class _Answer:
    """A transport that answers every call with one body."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def call(self, request: OperationRequest) -> RawResponse:
        del request
        return RawResponse(status=200, headers={"content-type": "application/json"}, body=self._body)


def _groups(body: bytes) -> FinancesV0Client:
    return FinancesV0Client(_Answer(body))


def _group_answer(original: str, converted: str, *, extra: str = "") -> bytes:
    group = f'{{"OriginalTotal": {{"CurrencyCode": "EUR", "CurrencyAmount": {original}}}, "ConvertedTotal": {{"CurrencyAmount": {converted}}}{extra}}}'
    return f'{{"payload": {{"FinancialEventGroupList": [{group}]}}}}'.encode()


@pytest.mark.os_agnostic
def test_an_amount_keeps_every_digit_a_float_would_round() -> None:
    answer = _groups(_group_answer("0.1", _LONG)).list_financial_event_groups()

    assert answer.payload is not None and answer.payload.financial_event_group_list is not None
    group = answer.payload.financial_event_group_list[0]
    assert group.converted_total is not None and group.original_total is not None
    assert group.converted_total.currency_amount == Decimal(_LONG)
    assert isinstance(group.original_total.currency_amount, Decimal)
    assert group.original_total.currency_amount + Decimal("0.2") == Decimal("0.3")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_an_amount_that_is_not_finite_is_refused_where_it_stands(constant: str) -> None:
    with pytest.raises(UnexpectedResponseError, match=r"OriginalTotal\.CurrencyAmount: Input should be a finite number"):
        _groups(_group_answer(constant, "1")).list_financial_event_groups()


@pytest.mark.os_agnostic
def test_an_answer_that_is_not_json_is_refused_as_the_float_decoder_refuses_it() -> None:
    with pytest.raises(UnexpectedResponseError, match=r"<body>: Invalid JSON: expected value at line 1 column 1$"):
        _groups(b"<html>").list_financial_event_groups()


@pytest.mark.os_agnostic
def test_an_answer_nested_too_deeply_is_refused_not_raised() -> None:
    # Where the stack has no limit (some CI runners) the reader gets through and the model refuses
    # the list instead; either way the caller gets the library's error, never a RecursionError.
    with pytest.raises(UnexpectedResponseError):
        _groups(b"[" * 100_000 + b"]" * 100_000).list_financial_event_groups()


@pytest.mark.os_agnostic
def test_a_decimal_is_written_as_a_json_number_not_as_text() -> None:
    body = pydantic_core.to_json(Currency(currency_code="EUR", currency_amount=Decimal("0.30")), by_alias=True, exclude_none=True)

    assert body == b'{"currencyCode":"EUR","currencyAmount":0.3}'


@pytest.mark.os_agnostic
def test_a_whole_decimal_is_written_as_an_integer_with_every_digit() -> None:
    body = pydantic_core.to_json(Currency(currency_amount=Decimal("123456789012345678901234567890")), by_alias=True, exclude_none=True)

    assert body == b'{"currencyAmount":123456789012345678901234567890}'


@pytest.mark.os_agnostic
def test_a_request_decimal_with_more_digits_than_a_json_number_carries_is_refused() -> None:
    with pytest.raises(ParameterValueError, match=r"Currency\.currency_amount cannot be written exactly as a JSON number"):
        check_request_body(Currency(currency_amount=Decimal(_LONG)), operation="createTransaction")


@pytest.mark.os_agnostic
def test_a_non_finite_decimal_in_a_plain_body_is_refused() -> None:
    # A model refuses NaN when it is built; a plain mapping reaches the body check.
    with pytest.raises(ParameterValueError, match="must be a finite number"):
        check_request_body({"amount": Decimal("NaN")}, operation="createTransaction")
