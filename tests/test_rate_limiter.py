"""The rate limiter's own rules: which answer headers it believes, and the buckets it keeps."""

from __future__ import annotations

import pytest

from lib_amazon_api.adapters.rate_limiter import MAX_OBSERVED_RATE, parse_rate_header

# Arabic-Indic digits one and zero, which float() reads as 10.
_ARABIC_INDIC_TEN = chr(0x0661) + chr(0x0660)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("header", ["2.0", "0.0167", "5", " 0.5 ", "500.0"])
def test_a_plain_decimal_rate_header_is_read(header: str) -> None:
    assert parse_rate_header(header) == float(header)


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "header",
    ["1_000", _ARABIC_INDIC_TEN, "1e300", "1e2", "+2", "-2", ".5", "2.", "0x10", "inf", "", "1234567.0", "2.0\n"],
)
def test_a_rate_header_that_is_not_a_plain_decimal_is_ignored(header: str) -> None:
    assert parse_rate_header(header) is None


@pytest.mark.os_agnostic
def test_a_rate_header_above_the_ceiling_is_ignored() -> None:
    assert parse_rate_header(str(MAX_OBSERVED_RATE)) == MAX_OBSERVED_RATE
    assert parse_rate_header(f"{MAX_OBSERVED_RATE + 0.5}") is None
