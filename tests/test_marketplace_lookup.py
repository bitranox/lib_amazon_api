"""resolve_marketplace: codes case-insensitively in ASCII, marketplace ids exactly as Amazon prints them."""

from __future__ import annotations

import pytest

from lib_amazon_api.domain import resolve_marketplace


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("a1pa6795ukmfr9", id="lower-case-id"),
        pytest.param("atvpdkikx0der", id="lower-case-us-id"),
        pytest.param("u" + chr(0x017F), id="long-s-upper-cases-to-US"),
        pytest.param(chr(0x0131) + "t", id="dotless-i-upper-cases-to-IT"),
        pytest.param("DE" + chr(0x00A0), id="no-break-space-padding"),
    ],
)
def test_text_that_only_unicode_case_folding_or_an_id_in_other_case_would_match_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="unknown marketplace"):
        resolve_marketplace(text)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(("text", "code"), [("de", "DE"), ("uk-NonAmazon", "UK-NONAMAZON"), (" us ", "US"), ("A1PA6795UKMFR9", "DE")])
def test_an_ascii_code_in_any_case_and_an_exact_id_still_resolve(text: str, code: str) -> None:
    assert resolve_marketplace(text).code == code
