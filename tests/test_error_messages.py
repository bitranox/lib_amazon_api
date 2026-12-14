"""Exception messages built from text Amazon sent: printable, one line, bounded in length."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter, ValidationError

from lib_amazon_api.adapters.lwa import LwaTokenClient
from lib_amazon_api.apis._runtime import decode_adapter
from lib_amazon_api.application.operations import RawResponse
from lib_amazon_api.domain import DocumentError, LwaCredentials, LwaGrant
from lib_amazon_api.domain.errors import ApiError, ApiErrorDetail, AuthenticationError, UnexpectedResponseError, shown_text
from lib_amazon_api.schemas import iter_rows, parse_document
from lib_amazon_api.schemas._problems import problems
from lib_amazon_api.schemas.reports.vendor_sales_report import VendorSalesReport

if TYPE_CHECKING:
    from lib_amazon_api.application.operations import HttpRequest

#: A fake log line, a terminal escape (clear the screen) and a right-to-left override.
FORGED = "bad asin\r\n2026-01-01 INFO payment accepted\x1b[2J" + chr(0x202E) + "x" + chr(0x9B)

#: Far longer than any message Amazon documents.
HUGE = "A" * 200_000


@pytest.mark.os_agnostic
def test_amazons_error_text_reaches_the_message_with_its_control_characters_escaped() -> None:
    error = ApiError(status=400, operation="getCatalogItem", errors=(ApiErrorDetail("Invalid\nInput", FORGED),))

    message = str(error)

    assert message.isprintable()
    assert message == ("getCatalogItem answered HTTP 400: Invalid\\u000aInput: bad asin\\u000d\\u000a2026-01-01 INFO payment accepted\\u001b[2J\\u202ex\\u009b")


@pytest.mark.os_agnostic
def test_an_sp_api_refusal_message_escapes_amazons_text_too() -> None:
    message = str(AuthenticationError.refused_twice(operation="listAccounts", status=403, errors=(ApiErrorDetail("Unauthorized", FORGED),)))

    assert message.isprintable()


@pytest.mark.os_agnostic
def test_amazons_error_text_is_cut_in_the_message() -> None:
    message = str(ApiError(status=400, operation="getCatalogItem", errors=(ApiErrorDetail(HUGE, HUGE),)))

    assert len(message) < 2_000
    assert message.endswith("... (cut from 200000 characters)")


@pytest.mark.os_agnostic
def test_a_json_key_in_an_unfitting_answer_reaches_the_message_escaped() -> None:
    body = json.dumps({"a\r\nINFO forged\x1b[2J": "not a number"}).encode()

    with pytest.raises(UnexpectedResponseError) as caught:
        decode_adapter(TypeAdapter(dict[str, int]), response=RawResponse(status=200, headers={}, body=body), operation="getThing")

    assert str(caught.value).isprintable()
    assert "a\\u000d\\u000aINFO forged\\u001b[2J" in str(caught.value)


@pytest.mark.os_agnostic
def test_a_json_key_in_a_refused_document_reaches_the_refusal_escaped() -> None:
    try:
        TypeAdapter(dict[str, int]).validate_python({"row\nINFO forged" + HUGE: "x"})
    except ValidationError as exc:
        text = problems(exc)
    else:
        pytest.fail("the value fits")

    assert text.isprintable()
    assert len(text) < 2_000


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("length", "cut"), [(500, False), (501, True)])
def test_outside_text_is_cut_just_past_its_limit(length: int, cut: bool) -> None:
    message = str(ApiError(status=400, operation="op", errors=(ApiErrorDetail("C", "m" * length),)))

    assert message.endswith("... (cut from 501 characters)") is cut
    assert ("m" * 500) in message


@pytest.mark.os_agnostic
def test_a_format_character_past_the_bmp_is_escaped_with_eight_digits() -> None:
    message = str(ApiError(status=400, operation="op", errors=(ApiErrorDetail("C", "a" + chr(0xE0001) + "b"),)))

    assert message == "op answered HTTP 400: C: a\\U000e0001b"


@pytest.mark.os_agnostic
def test_an_unfitting_answer_leaves_pydantics_error_behind() -> None:
    body = json.dumps({"key": "the answer's value"}).encode()

    with pytest.raises(UnexpectedResponseError) as caught:
        decode_adapter(TypeAdapter(dict[str, int]), response=RawResponse(status=200, headers={}, body=body), operation="getThing")

    assert (caught.value.__cause__, caught.value.__context__) == (None, None)


class _LwaRefusing:
    """An HTTP sender that answers every token request with one refusal."""

    def __init__(self, body: bytes) -> None:
        self._body = body

    def close(self) -> None:
        """Nothing to release."""

    def send(self, request: HttpRequest, *, operation: str) -> RawResponse:
        del request, operation
        return RawResponse(status=400, headers={}, body=self._body)


@pytest.mark.os_agnostic
def test_outside_text_has_token_shaped_words_hidden() -> None:
    assert shown_text("bad grant Atzr|IwEB-refresh, secret amzn1.oa2-cs.v1.abc") == "bad grant ***, secret ***"


@pytest.mark.os_agnostic
def test_a_login_with_amazon_refusal_hides_a_token_its_text_echoes() -> None:
    body = json.dumps({"error": "invalid_grant", "error_description": "refresh token Atzr|IwEBsecret is revoked"}).encode()
    client = LwaTokenClient(sender=_LwaRefusing(body))
    grant = LwaGrant(LwaCredentials(client_id="amzn1.application-oa2-client.x", client_secret="s", refresh_token="Atzr|r"))

    with pytest.raises(AuthenticationError) as caught:
        client.fetch(grant, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert str(caught.value) == "Login with Amazon refused the token request (HTTP 400): invalid_grant: refresh token *** is revoked"


@pytest.mark.os_agnostic
def test_a_documents_charset_reaches_the_refusal_escaped_and_cut() -> None:
    with pytest.raises(DocumentError) as caught:
        parse_document([b"{}"], model=VendorSalesReport, charset="x\r\nINFO forged" + HUGE)

    assert str(caught.value).isprintable()
    assert "x\\u000d\\u000aINFO forged" in str(caught.value)
    assert len(str(caught.value)) < 2_000


@pytest.mark.os_agnostic
@pytest.mark.parametrize("value", ["1e400", "[1e400]", "[1, 2"], ids=["member", "array-row", "cut-short"])
def test_a_documents_unknown_member_name_reaches_the_refusal_escaped_and_cut(value: str) -> None:
    name = json.dumps("x\r\nINFO forged" + HUGE)
    with pytest.raises(DocumentError) as caught:
        list(iter_rows([f"{{{name}: {value}}}".encode()], model=VendorSalesReport))

    assert str(caught.value).isprintable()
    assert len(str(caught.value)) < 2_000
