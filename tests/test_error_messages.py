"""Exception messages built from text Amazon sent: printable, one line, bounded in length."""

from __future__ import annotations

import json

import pytest
from pydantic import TypeAdapter, ValidationError

from lib_amazon_api.apis._runtime import decode_adapter
from lib_amazon_api.application.operations import RawResponse
from lib_amazon_api.domain.errors import ApiError, ApiErrorDetail, AuthenticationError, UnexpectedResponseError
from lib_amazon_api.schemas._problems import problems

#: A fake log line, a terminal escape (clear the screen) and a right-to-left override.
FORGED = "bad asin\r\n2026-01-01 INFO payment accepted\x1b[2J" + chr(0x202E) + "x" + chr(0x9B)

#: Far longer than any message Amazon documents.
HUGE = "A" * 200_000


@pytest.mark.os_agnostic
def test_amazons_error_text_reaches_the_message_with_its_control_characters_escaped() -> None:
    error = ApiError(status=400, operation="getCatalogItem", errors=(ApiErrorDetail("Invalid\nInput", FORGED),))

    message = str(error)

    assert message.isprintable()
    assert message == (
        "getCatalogItem answered HTTP 400: Invalid\\u000aInput: bad asin\\u000d\\u000a2026-01-01 INFO payment accepted"
        "\\u001b[2J\\u202ex\\u009b"
    )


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
        decode_adapter(TypeAdapter(dict[str, int]), RawResponse(status=200, headers={}, body=body), operation="getThing")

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
        decode_adapter(TypeAdapter(dict[str, int]), RawResponse(status=200, headers={}, body=body), operation="getThing")

    assert (caught.value.__cause__, caught.value.__context__) == (None, None)
