"""Numbers in answers, documents and request bodies: every reader refuses what JSON cannot hold, no number costs more than its text.

A number Amazon sends (or a caller builds) can carry an exponent of a million: turning it into an
integer would take seconds and megabytes. Every reader refuses a number past the range of a double
(``1e400`` would become infinity, which a dump writes as ``null``) wherever it stands, NaN and
Infinity too, and refuses it in the same words; and a dump never drops digits of an amount.
"""

from __future__ import annotations

import codecs
import time
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter
from pydantic_core import PydanticSerializationError, to_jsonable_python

from lib_amazon_api.apis._runtime import AmazonDecimal, FiniteJsonValue, Limits, check_request_body, decode_adapter, decode_exact_model, decode_model
from lib_amazon_api.apis.finances_v0.models import Currency, ListFinancialEventGroupsResponse
from lib_amazon_api.apis.listings_items_2021_08_01.models import Item
from lib_amazon_api.application.operations import RawResponse
from lib_amazon_api.domain import DocumentError, ParameterValueError, UnexpectedResponseError
from lib_amazon_api.schemas import iter_rows, parse_document, parse_notification
from lib_amazon_api.schemas.reports.vendor_sales_report import VendorSalesReport

if TYPE_CHECKING:
    from collections.abc import Callable

# Far past any double: as an integer it has a million digits.
_HOSTILE = "1e1000000"
# Well above what any of these takes on a slow runner, far below what the hostile exponent took.
_QUICK = 1.0
_GROUPS = '{"payload":{"NextToken":"t","FinancialEventGroupList":[{"FinancialEventGroupId":"g","OriginalTotal":{"CurrencyCode":"EUR","CurrencyAmount":1.5}}]}}'


def _answer(body: str | bytes) -> RawResponse:
    return RawResponse(status=200, headers={}, body=body.encode() if isinstance(body, str) else body)


def _refusal(decoder: str, body: str | bytes) -> str:
    """Return the message the decoder (``plain`` or ``exact``) refuses ``body`` with."""
    decode = decode_model if decoder == "plain" else decode_exact_model
    with pytest.raises(UnexpectedResponseError) as caught:
        decode(ListFinancialEventGroupsResponse, response=_answer(body), operation="op")
    return str(caught.value)


@pytest.mark.os_agnostic
def test_a_hostile_exponent_in_a_request_amount_is_refused_at_once_and_named() -> None:
    started = time.perf_counter()
    with pytest.raises(ParameterValueError, match=r"^createTransaction: Currency\.currency_amount cannot be written exactly as a JSON number"):
        check_request_body(Currency(currency_amount=Decimal(_HOSTILE)), operation="createTransaction")

    assert time.perf_counter() - started < _QUICK


@pytest.mark.os_agnostic
def test_a_hostile_exponent_in_a_plain_body_is_refused_at_once_and_named() -> None:
    started = time.perf_counter()
    with pytest.raises(ParameterValueError, match=r"^op: body\['amount'\] cannot be written exactly as a JSON number"):
        check_request_body({"amount": Decimal(_HOSTILE)}, operation="op")

    assert time.perf_counter() - started < _QUICK


@pytest.mark.os_agnostic
@pytest.mark.parametrize("dump", [Currency.model_dump_json, to_jsonable_python], ids=["model_dump_json", "to_jsonable_python"])
def test_a_dump_of_a_hostile_exponent_is_refused_at_once_and_named(dump: Callable[[Currency], object]) -> None:
    model = Currency(currency_amount=Decimal(_HOSTILE))
    started = time.perf_counter()
    with pytest.raises(PydanticSerializationError, match=r"Currency\.currency_amount cannot be written exactly as a JSON number"):
        dump(model)

    assert time.perf_counter() - started < _QUICK


@pytest.mark.os_agnostic
@pytest.mark.parametrize("literal", [_HOSTILE, f"-{_HOSTILE}", "1e400"])
def test_an_answer_amount_past_a_double_is_refused_at_once_by_both_decoders(literal: str) -> None:
    body = _GROUPS.replace("1.5", literal)
    started = time.perf_counter()

    plain, exact = _refusal("plain", body), _refusal("exact", body)

    assert time.perf_counter() - started < _QUICK
    assert plain == exact
    assert plain.endswith("OriginalTotal.CurrencyAmount: Input should be a finite number")


@pytest.mark.os_agnostic
def test_a_tiny_answer_amount_is_kept_and_its_dump_refused_at_once() -> None:
    answer = decode_exact_model(ListFinancialEventGroupsResponse, response=_answer(_GROUPS.replace("1.5", "1e-1000000")), operation="op")
    started = time.perf_counter()

    with pytest.raises(PydanticSerializationError, match=r"Currency\.currency_amount cannot be written exactly"):
        answer.model_dump_json()

    assert time.perf_counter() - started < _QUICK


@pytest.mark.os_agnostic
def test_a_decoded_amount_past_a_doubles_digits_is_kept_and_its_dump_refused() -> None:
    answer = decode_exact_model(ListFinancialEventGroupsResponse, response=_answer(_GROUPS.replace("1.5", "1234567890.123456789")), operation="op")

    assert answer.payload is not None and answer.payload.financial_event_group_list is not None
    total = answer.payload.financial_event_group_list[0].original_total
    assert total is not None and total.currency_amount == Decimal("1234567890.123456789")
    with pytest.raises(PydanticSerializationError, match=r"Currency\.currency_amount cannot be written exactly as a JSON number"):
        answer.model_dump_json()
    with pytest.raises(PydanticSerializationError, match=r"Currency\.currency_amount cannot be written exactly as a JSON number"):
        to_jsonable_python(answer)


@pytest.mark.os_agnostic
def test_a_built_amount_past_a_doubles_digits_is_not_dumped_rounded() -> None:
    with pytest.raises(PydanticSerializationError, match=r"Currency\.currency_amount cannot be written exactly"):
        Currency(currency_amount=Decimal("12345678901234.567")).model_dump_json()


@pytest.mark.os_agnostic
@pytest.mark.parametrize("literal", ["0.1", "1e-5", "2.50", "1e300"])
def test_an_undeclared_member_dumps_alike_whichever_decoder_read_it(literal: str) -> None:
    body = _answer(_GROUPS.replace('"g"', f'"g","NewAmazonField":{literal}'))

    plain = decode_model(ListFinancialEventGroupsResponse, response=body, operation="op")
    exact = decode_exact_model(ListFinancialEventGroupsResponse, response=body, operation="op")

    assert exact.model_dump_json() == plain.model_dump_json()
    assert to_jsonable_python(exact) == to_jsonable_python(plain)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "body",
    [
        codecs.BOM_UTF8 + _GROUPS.encode(),
        _GROUPS.encode("utf-16"),
        _GROUPS.encode("utf-16-le"),
        _GROUPS.replace('"t"', '"\\ud800"').encode(),
        _GROUPS.replace('"t"', '"\\udc00x"').encode(),
        _GROUPS.replace('"t"', "9" * 5000).encode(),
        _GROUPS.replace('"g"', "[1, 2]").encode(),
        _GROUPS.replace('{"FinancialEventGroupId"', '[{"FinancialEventGroupId"').replace("1.5}}]", "1.5}}]]"),
    ],
    ids=["utf8-bom", "utf16", "utf16-le", "lone-high-surrogate", "lone-low-surrogate", "long-integer", "array-for-text", "array-for-object"],
)
def test_the_exact_decoder_refuses_what_the_plain_one_refuses_in_its_words(body: bytes | str) -> None:
    assert _refusal("exact", body) == _refusal("plain", body)


@pytest.mark.os_agnostic
def test_a_surrogate_pair_escape_is_read_by_both_decoders() -> None:
    body = _answer(_GROUPS.replace('"t"', '"\\ud83d\\ude00 \\\\ud800"'))

    plain = decode_model(ListFinancialEventGroupsResponse, response=body, operation="op")
    exact = decode_exact_model(ListFinancialEventGroupsResponse, response=body, operation="op")

    assert exact.payload is not None and exact.payload.next_token == "\U0001f600 \\ud800"
    assert exact.model_dump_json() == plain.model_dump_json()


@pytest.mark.os_agnostic
@pytest.mark.parametrize("literal", ["1e400", "-1e400", "NaN", "Infinity", '[1, {"x": 1e400}]'])
@pytest.mark.parametrize("decoder", ["plain", "exact"])
def test_a_non_finite_number_in_an_undeclared_member_is_refused(decoder: str, literal: str) -> None:
    message = _refusal(decoder, _GROUPS.replace('"g"', f'"g","NewAmazonField":{literal}'))

    assert message.endswith("FinancialEventGroupList.0.NewAmazonField: Input should be a finite number")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("literal", ["1e400", "NaN"])
def test_a_non_finite_number_in_a_free_form_answer_is_refused(literal: str) -> None:
    adapter: TypeAdapter[dict[str, FiniteJsonValue]] = TypeAdapter(dict[str, FiniteJsonValue])

    with pytest.raises(UnexpectedResponseError, match=r"op answered .*: x: Input should be a finite number$"):
        decode_adapter(adapter, response=_answer(f'{{"x": {{"y": [{literal}]}}}}'), operation="op")
    with pytest.raises(UnexpectedResponseError, match=r"attributes\.size: Input should be a finite number$"):
        decode_model(Item, response=_answer(f'{{"sku": "s", "attributes": {{"size": {literal}}}}}'), operation="op")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("member", ['"x": 1e400', '"x": [1e400]', '"salesByAsin": [{"asin": "B0", "x": 1e400}]'])
def test_a_document_with_an_overflowing_number_anywhere_is_refused_by_every_reader(member: str) -> None:
    content = f'{{"reportSpecification": {{"reportType": "GET_VENDOR_SALES_REPORT"}}, {member}}}'.encode()

    with pytest.raises(DocumentError, match="Input should be a finite number"):
        parse_document([content], model=VendorSalesReport)
    with pytest.raises(DocumentError, match="Input should be a finite number"):
        list(iter_rows([content], model=VendorSalesReport))


@pytest.mark.os_agnostic
@pytest.mark.parametrize("where", ['"Payload": {"price": 1e400}', '"Payload": {}, "Extra": [1e400]'])
def test_a_notification_with_an_overflowing_number_is_refused(where: str) -> None:
    with pytest.raises(DocumentError, match="Input should be a finite number"):
        parse_notification(f'{{"NotificationType": "NEW_TYPE_EXAMPLE", {where}}}')


@pytest.mark.os_agnostic
def test_a_document_refusal_is_worded_alike_whole_and_row_by_row() -> None:
    content = b'{"reportSpecification": {"reportType": "GET_VENDOR_SALES_REPORT", "marketplaceIds": "A1"}}'

    with pytest.raises(DocumentError) as whole:
        parse_document([content], model=VendorSalesReport)
    with pytest.raises(DocumentError) as rows:
        list(iter_rows([content], model=VendorSalesReport))

    assert "marketplaceIds: Input should be a valid array" in str(whole.value)
    assert "marketplaceIds: Input should be a valid array" in str(rows.value)


@pytest.mark.os_agnostic
def test_an_amount_outside_a_model_is_written_and_refused_as_in_one() -> None:
    adapter: TypeAdapter[list[AmazonDecimal]] = TypeAdapter(list[AmazonDecimal])

    assert adapter.dump_json([Decimal("0.50"), Decimal("12")]) == b"[0.5,12]"
    with pytest.raises(PydanticSerializationError, match="the amount cannot be written exactly as a JSON number"):
        adapter.dump_json([Decimal("1234567890.123456789")])


@pytest.mark.os_agnostic
def test_a_unique_list_holding_an_unwritable_amount_is_refused_where_it_stands() -> None:
    items = [Currency(currency_amount=Decimal("1234567890.123456789")), Currency(currency_amount=Decimal(1))]

    with pytest.raises(ParameterValueError, match=r"^op: Currency\.currency_amount cannot be written exactly"):
        check_request_body(items, operation="op", limits=Limits(unique_items=True))
