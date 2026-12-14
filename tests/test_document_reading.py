"""Reading report documents into their typed models: whole with a byte limit, or row by row.

Amazon's example documents are the fixtures; the scanner's hard cases (strings holding brackets
and escapes, an escape split across two pieces, members in any order, a document cut short, a
row over the limit) are written out here, each as small as it can be.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from cpu_cost import growth_ratio
from generate.naming import schema_module_name
from generate.schemas_driver import EXAMPLE_FILES, SCHEMA_FILES
from pydantic import BaseModel

from lib_amazon_api.domain import DocumentError, DocumentLimits
from lib_amazon_api.schemas import Audience, DocumentPart, iter_rows, parse_document, report_model
from lib_amazon_api.schemas._registry import FEEDS, REPORTS
from lib_amazon_api.schemas.feeds.listings_feed_processing_report_schema_v2 import ListingsFeedProcessingReport
from lib_amazon_api.schemas.reports.seller_sales_and_traffic_report import SellerSalesAndTrafficReport
from lib_amazon_api.schemas.reports.vendor_sales_report import ReportSpecification, SalesByAsin, VendorSalesReport

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

SPEC = Path(__file__).resolve().parent.parent / "spec" / "schemas"
_DOCUMENT_FILES = [relative for relative in SCHEMA_FILES if relative.startswith("reports/")] + ["feeds/listings-feed-processing-report-schema-v2.json"]


def _model(relative: str) -> type[BaseModel]:
    kind, _, name = relative.partition("/")
    module = f"{kind}.{schema_module_name(Path(name).stem)}"
    entry = next(row for row in (*REPORTS, *FEEDS) if row.module == module)
    root = entry.load()
    assert isinstance(root, type)
    assert issubclass(root, BaseModel)
    return root


def _examples(relative: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = list(json.loads((SPEC / relative).read_text(encoding="utf-8")).get("examples", []))
    instance = relative.replace(".json", ".example.json")
    if instance in EXAMPLE_FILES:
        found.append(json.loads((SPEC / instance).read_text(encoding="utf-8")))
    return found


def _pieces(content: bytes, size: int) -> list[bytes]:
    return [content[start : start + size] for start in range(0, len(content), size)]


def _rebuilt(model: type[BaseModel], parts: list[DocumentPart]) -> BaseModel:
    """The root model put together again from what iter_rows handed out (every example's arrays are arrays, never null)."""
    fields: dict[str, Any] = {}
    for name, value in parts:
        if _is_rows(model, name):
            fields.setdefault(name, []).append(value)
        else:
            fields[name] = value
    return model.model_validate(fields)


def _is_rows(model: type[BaseModel], name: str) -> bool:
    return "list[" in str(model.model_fields[name].annotation)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("relative", [relative for relative in _DOCUMENT_FILES if _examples(relative)])
@pytest.mark.parametrize("size", [1, 7, 65536])
def test_every_amazon_example_reads_the_same_row_by_row_as_whole_in_pieces_of_any_size(relative: str, size: int) -> None:
    model = _model(relative)
    for example in _examples(relative):
        content = json.dumps(example, indent=1).encode()
        rows = [array for array, value in example.items() if isinstance(value, list)]

        parts = list(iter_rows(_pieces(content, size), model=model))

        whole = parse_document(_pieces(content, size), model=model)
        assert _rebuilt(model, parts) == whole
        assert sum(_is_rows(model, part.name) for part in parts) == sum(len(example[array]) for array in rows)


@pytest.mark.os_agnostic
def test_rows_come_out_one_by_one_as_their_models_and_the_specification_once_where_the_document_has_it() -> None:
    content = b'{"salesByAsin": [{"asin": "B0EXAMPLE1"}], "reportSpecification": {"reportType": "GET_VENDOR_SALES_REPORT"}, "salesAggregate": []}'

    parts = list(iter_rows([content], model=VendorSalesReport))

    assert [(part.name, type(part.value)) for part in parts] == [("sales_by_asin", SalesByAsin), ("report_specification", ReportSpecification)]
    assert parts[0].value == SalesByAsin(asin="B0EXAMPLE1")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("size", [1, 2, 3, 1000])
def test_brackets_quotes_and_escapes_inside_strings_do_not_end_a_row(size: int) -> None:
    asin = 'B0 "]}{[," \\ \\" end'
    rows = [{"asin": asin, "unknownNested": [[1, {"a": "]"}], []]}, {"asin": "\\"}]
    content = json.dumps({"salesByAsin": rows}).encode()

    parts = list(iter_rows(_pieces(content, size), model=VendorSalesReport))

    values = [part.value for part in parts]
    assert all(isinstance(value, SalesByAsin) for value in values)
    assert [getattr(value, "asin", None) for value in values] == [asin, "\\"]
    assert getattr(values[0], "model_extra", {}) == {"unknownNested": [[1, {"a": "]"}], []]}


@pytest.mark.os_agnostic
def test_an_escape_split_across_two_pieces_is_read_as_one() -> None:
    content = b'{"salesByAsin": [{"asin": "A\\"B"}]}'
    split = content.index(b"\\") + 1

    (part,) = iter_rows([content[:split], content[split:]], model=VendorSalesReport)

    assert getattr(part.value, "asin", None) == 'A"B'


@pytest.mark.os_agnostic
def test_a_member_the_model_does_not_declare_is_handed_out_as_json_values_row_by_row() -> None:
    content = b'{"futureRows": [{"x": 1}, 2], "futureNote": {"y": [3]}, "salesByAsin": null}'

    parts = list(iter_rows([content], model=VendorSalesReport))

    assert parts == [
        DocumentPart("futureRows", {"x": 1}),
        DocumentPart("futureRows", 2),
        DocumentPart("futureNote", {"y": [3]}),
        DocumentPart("sales_by_asin", None),
    ]


@pytest.mark.os_agnostic
def test_an_empty_document_and_empty_arrays_hand_out_nothing() -> None:
    assert list(iter_rows([b" { } "], model=VendorSalesReport)) == []
    assert list(iter_rows([b'{"salesByAsin": [ ]}'], model=VendorSalesReport)) == []


@pytest.mark.os_agnostic
def test_a_utf8_byte_order_mark_is_skipped_even_split_across_pieces() -> None:
    content = b'\xef\xbb\xbf{"salesByAsin": [{"asin": "B0EXAMPLE1"}]}'

    assert len(list(iter_rows([content[:1], content[1:2], content[2:]], model=VendorSalesReport))) == 1
    assert parse_document([content], model=VendorSalesReport).sales_by_asin == [SalesByAsin(asin="B0EXAMPLE1")]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b'{"salesByAsin": [{"asin": "B0', "cut short"),
        (b'{"salesByAsin": [{"asin": "B0"}', "cut short"),
        (b'{"salesByAsin": [{"asin": "B0"}]', "cut short"),
        (b'{"salesByAsin"', "cut short"),
        (b"", "cut short"),
        (b'[{"asin": "B0"}]', "not a JSON object of rows"),
        (b'{"salesByAsin": [{"asin": "B0"}]} {}', "data follows its end"),
        (b'{"salesByAsin": [{"asin": "B0"} {"asin": "B1"}]}', "expected ',' or ']'"),
        (b'{"salesByAsin": [{"asin": "B0"},]}', "row 1 of sales_by_asin does not fit its model"),
        (b'{"salesByAsin": [{"asin": "B0"}],}', "a member name must be a string"),
        (b"{salesByAsin: []}", "a member name must be a string"),
        (b'{"salesByAsin" []}', "expected ':'"),
        (b'{"salesByAsin": [{"asin": B0}]}', "row 0 of sales_by_asin does not fit its model"),
    ],
)
def test_a_broken_document_is_refused_with_what_broke(content: bytes, reason: str) -> None:
    with pytest.raises(DocumentError, match=reason):
        list(iter_rows([content], model=VendorSalesReport))


@pytest.mark.os_agnostic
def test_a_row_that_does_not_fit_its_model_names_the_row_and_field_but_no_value() -> None:
    content = b'{"salesByAsin": [{"asin": "B0"}, {"asin": "B1", "shippedUnits": "SECRET-TEXT"}]}'

    with pytest.raises(DocumentError, match=r"row 1 of sales_by_asin does not fit its model: shippedUnits: ") as caught:
        list(iter_rows([content], model=VendorSalesReport))

    assert "SECRET-TEXT" not in str(caught.value)
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)


def _row_document(asin: str) -> bytes:
    return b'{"salesByAsin": [{"asin": "' + asin.encode() + b'"}]}'


@pytest.mark.os_agnostic
def test_a_row_longer_than_the_row_limit_is_refused_and_one_at_the_limit_is_read() -> None:
    row = b'{"asin": "' + b"A" * 100 + b'"}'
    content = b'{"salesByAsin": [' + row + b"]}"

    assert len(list(iter_rows(_pieces(content, 10), model=VendorSalesReport, limits=DocumentLimits(max_row_bytes=len(row))))) == 1
    with pytest.raises(DocumentError, match=r"row 0 of sales_by_asin is longer than 111 bytes \(\[amazon.documents\] max_row_bytes\)"):
        list(iter_rows(_pieces(content, 10), model=VendorSalesReport, limits=DocumentLimits(max_row_bytes=len(row) - 1)))


@pytest.mark.os_agnostic
def test_a_document_cut_short_inside_a_string_stops_at_the_row_limit_without_reading_the_rest() -> None:
    pulled: list[int] = []

    def endless() -> Iterator[bytes]:
        yield b'{"salesByAsin": [{"asin": "'
        while True:
            pulled.append(1)
            yield b"x" * 1000

    with pytest.raises(DocumentError, match="longer than 5000 bytes"):
        list(iter_rows(endless(), model=VendorSalesReport, limits=DocumentLimits(max_row_bytes=5000)))

    assert len(pulled) == 5


@pytest.mark.os_agnostic
def test_the_other_root_members_obey_the_row_limit_too() -> None:
    content = b'{"reportSpecification": {"reportType": "' + b"R" * 50 + b'"}}'

    with pytest.raises(DocumentError, match="the member report_specification is longer than 40 bytes"):
        list(iter_rows([content], model=VendorSalesReport, limits=DocumentLimits(max_row_bytes=40)))


@pytest.mark.os_agnostic
def test_a_whole_document_over_the_document_limit_is_refused_before_the_rest_is_read() -> None:
    content = _row_document("B" * 100)
    pulled: list[bytes] = []

    def counted() -> Iterator[bytes]:
        for piece in _pieces(content, 10):
            pulled.append(piece)
            yield piece

    assert parse_document([content], model=VendorSalesReport, limits=DocumentLimits(max_document_bytes=len(content))).sales_by_asin is not None
    with pytest.raises(DocumentError, match=r"longer than 50 bytes \(\[amazon.documents\] max_document_bytes\): read it row by row with iter_rows"):
        parse_document(counted(), model=VendorSalesReport, limits=DocumentLimits(max_document_bytes=50))
    assert len(pulled) == 6


@pytest.mark.os_agnostic
def test_a_whole_document_that_is_not_json_or_does_not_fit_is_refused_naming_no_value() -> None:
    with pytest.raises(DocumentError, match="the document does not fit its model"):
        parse_document([b'{"salesByAsin": ['], model=VendorSalesReport)
    with pytest.raises(DocumentError, match=r"salesByAsin\.0\.shippedUnits") as caught:
        parse_document([b'{"salesByAsin": [{"shippedUnits": "SECRET-TEXT"}]}'], model=VendorSalesReport)
    assert "SECRET-TEXT" not in str(caught.value)


@pytest.mark.os_agnostic
def test_a_whole_document_that_is_not_json_is_refused_with_the_reader_s_own_words() -> None:
    with pytest.raises(DocumentError, match=r"^the document does not fit its model: EOF while parsing a list at line 1 column 17$"):
        parse_document([b'{"salesByAsin": ['], model=VendorSalesReport)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_whole_document_holding_a_non_finite_number_anywhere_is_refused(constant: str) -> None:
    # An undeclared member takes any value, so only the reader can refuse the word.
    for content in (f'{{"salesByAsin": [], "unlisted": {constant}}}', f'{{"salesByAsin": [{{"asin": "B0", "unlisted": [{constant}]}}]}}'):
        with pytest.raises(DocumentError, match=r"^the document does not fit its model: (expected value|invalid number) at line 1 column \d+$"):
            parse_document([content.encode()], model=VendorSalesReport)


@pytest.mark.os_agnostic
def test_a_whole_document_naming_nan_inside_a_string_is_read() -> None:
    content = b'{"salesByAsin": [{"asin": "NaN-Infinity-B0"}]}'

    assert parse_document([content], model=VendorSalesReport).sales_by_asin == [SalesByAsin(asin="NaN-Infinity-B0")]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("charset", [None, "UTF-8", "utf8", "us-ascii", "utf-8-sig"])
def test_utf8_and_its_spellings_are_read_as_utf8(charset: str | None) -> None:
    content = _row_document("Gr\u00fc\u00dfe")

    (part,) = iter_rows([content], model=VendorSalesReport, charset=charset)

    assert getattr(part.value, "asin", None) == "Gr\u00fc\u00dfe"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("charset", ["ISO-8859-1", "windows-1252", "latin-1", "cp1250", "iso-8859-15", "koi8-r", "cp437", "mac_roman"])
def test_a_single_byte_charset_that_keeps_ascii_is_decoded_with_it(charset: str) -> None:
    content = b'{"salesByAsin": [{"asin": "Caf\xe9"}]}'

    (part,) = iter_rows(_pieces(content, 3), model=VendorSalesReport, charset=charset)

    assert getattr(part.value, "asin", None) == b"Caf\xe9".decode(charset)
    assert parse_document([content], model=VendorSalesReport, charset=charset).sales_by_asin == [part.value]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("charset", ["Shift_JIS", "Big5", "GB18030", "UTF-16", "UTF-32"])
def test_a_charset_whose_multibyte_characters_may_hold_a_quote_or_backslash_is_refused(charset: str) -> None:
    content = _row_document("B0")

    with pytest.raises(DocumentError, match=rf"charset '{charset}' is not supported"):
        list(iter_rows([content], model=VendorSalesReport, charset=charset))
    with pytest.raises(DocumentError, match=rf"charset '{charset}' is not supported"):
        parse_document([content], model=VendorSalesReport, charset=charset)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("charset", ["raw_unicode_escape", "unicode_escape", "iso2022_jp", "charmap"])
def test_a_charset_that_rewrites_ascii_bytes_is_refused_before_a_quote_escape_can_split_a_string(charset: str) -> None:
    # An escaped quote inside one string: an escape-decoding charset would turn it into a real quote,
    # closing the string early and making the rest of the value into fields of their own.
    content = b'{"salesByAsin": [{"asin": "B0X\\u0022, \\u0022orderedUnits\\u0022: 7, \\u0022z\\u0022: \\u0022"}]}'

    with pytest.raises(DocumentError, match=rf"charset '{charset}' is not supported"):
        list(iter_rows([content], model=VendorSalesReport, charset=charset))
    with pytest.raises(DocumentError, match=rf"charset '{charset}' is not supported"):
        parse_document([content], model=VendorSalesReport, charset=charset)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("charset", ["base64", "rot13", "hex", "zlib", "bz2", "uu", "quopri", "idna", "undefined"])
def test_a_charset_naming_a_codec_that_is_no_single_byte_text_codec_is_refused_as_a_document_error(charset: str) -> None:
    content = _row_document("B0")

    with pytest.raises(DocumentError, match=rf"charset '{charset}' is not supported"):
        list(iter_rows([content], model=VendorSalesReport, charset=charset))
    with pytest.raises(DocumentError, match=rf"charset '{charset}' is not supported"):
        parse_document([content], model=VendorSalesReport, charset=charset)


@pytest.mark.os_agnostic
def test_a_single_byte_charset_off_the_list_is_refused_naming_the_supported_ones() -> None:
    # palmos decodes each byte alone and keeps ASCII, yet is not on the list: the refusal must not
    # claim that every single-byte charset is read.
    with pytest.raises(DocumentError) as caught:
        parse_document([_row_document("B0")], model=VendorSalesReport, charset="palmos")

    assert str(caught.value) == (
        "the document's charset 'palmos' is not supported: JSON is read as UTF-8 or one of the supported single-byte charsets "
        "(ISO-8859-x, windows-125x, the DOS code pages, KOI8, the Mac code pages and a few more); "
        "decode the content yourself and pass it encoded as UTF-8"
    )


@pytest.mark.os_agnostic
def test_an_unknown_charset_and_a_byte_the_charset_lacks_are_refused() -> None:
    with pytest.raises(DocumentError, match="charset 'x-no-such' is unknown"):
        list(iter_rows([b"{}"], model=VendorSalesReport, charset="x-no-such"))
    with pytest.raises(DocumentError, match="not cp1252"):
        list(iter_rows([b'{"salesByAsin": [{"asin": "\x81"}]}'], model=VendorSalesReport, charset="windows-1252"))


@pytest.mark.os_agnostic
def test_the_feed_processing_report_reads_row_by_row_with_items_as_json_values() -> None:
    example = _examples("feeds/listings-feed-processing-report-schema-v2.json")[-1]

    parts = list(iter_rows([json.dumps(example).encode()], model=ListingsFeedProcessingReport))

    assert [part.name for part in parts].count("issues") == len(example["issues"])
    assert [part.value for part in parts if part.name == "items"] == example["items"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("row", REPORTS, ids=lambda row: row.module)
def test_every_report_type_finds_its_root_model_which_is_a_model_class(row: Any) -> None:
    model = report_model(row.report_type, audience=row.audience)

    assert model is row.load()
    assert issubclass(model, BaseModel)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("report_type", ["GET_COUPON_PERFORMANCE_REPORT", "GET_SALES_AND_TRAFFIC_REPORT"])
@pytest.mark.parametrize("audience", ["vendor", "Vendor"])
def test_an_audience_given_as_text_is_refused_naming_what_to_pass(report_type: str, audience: str) -> None:
    untyped: Any = audience

    with pytest.raises(TypeError, match=rf"^the audience '{audience}' is a str; pass an Audience, for example Audience.VENDOR$"):
        report_model(report_type, audience=untyped)


@pytest.mark.os_agnostic
def test_the_coupon_report_needs_its_audience_and_an_unknown_report_type_is_named() -> None:
    assert report_model("GET_COUPON_PERFORMANCE_REPORT", audience=Audience.SELLER).__name__ == "SellerCouponReport"
    assert report_model("GET_SALES_AND_TRAFFIC_REPORT", audience=Audience.VENDOR) is SellerSalesAndTrafficReport
    with pytest.raises(LookupError, match=r"'GET_COUPON_PERFORMANCE_REPORT' has one schema per audience \(seller, vendor\): pass audience="):
        report_model("GET_COUPON_PERFORMANCE_REPORT")
    with pytest.raises(LookupError, match="models the report type 'GET_MERCHANT_LISTINGS_ALL_DATA'"):
        report_model("GET_MERCHANT_LISTINGS_ALL_DATA")


def _sales_report(rows: int) -> bytes:
    row = json.dumps(_examples("reports/sellerSalesAndTrafficReport.json")[0]["salesAndTrafficByAsin"][0]).encode()
    return b'{"salesAndTrafficByAsin": [' + b",".join([row] * rows) + b"]}"


def _count_rows(content: bytes, piece: int) -> Callable[[], object]:
    pieces = _pieces(content, piece)

    def run() -> object:
        return sum(1 for _ in iter_rows(pieces, model=SellerSalesAndTrafficReport))

    return run


@pytest.mark.os_agnostic
def test_row_by_row_reading_costs_the_same_cpu_time_per_byte_for_a_document_eight_times_larger() -> None:
    """Linear in the document: about 1, where rescanning the held bytes for every piece would read about 8."""
    small, large = _sales_report(200), _sales_report(1600)

    ratio = growth_ratio(_count_rows(small, 65536), len(small), _count_rows(large, 65536), len(large))

    assert ratio < 3, f"8x the document cost {ratio:.2f}x as much CPU time per byte"


@pytest.mark.os_agnostic
def test_a_long_string_costs_the_same_cpu_time_per_byte_in_one_piece_or_many() -> None:
    """A longer string, in one piece or many: each piece is scanned once and the pieces are joined once at the end.

    Rescanning or re-joining the bytes held so far for every piece makes the cost per byte grow with the
    string. The last arm makes the string sixteen times longer in 16-byte pieces, long enough that such
    copies outweigh the work done per piece (measured: about 6x per byte when they are re-joined, 1x as written).
    """
    small, large = _row_document("e\\\\" * 2000), _row_document("e\\\\" * 16000)
    many_small, many_large = _row_document("e\\\\" * 16000), _row_document("e\\\\" * 256000)
    limits = DocumentLimits(max_row_bytes=1024 * 1024)

    def reading(content: bytes, piece: int) -> Callable[[], object]:
        pieces = _pieces(content, piece)
        return lambda: list(iter_rows(pieces, model=VendorSalesReport, limits=limits))

    assert growth_ratio(reading(small, len(small)), len(small), reading(large, len(large)), len(large)) < 3
    assert growth_ratio(reading(small, 7), len(small), reading(large, 7), len(large)) < 3
    assert growth_ratio(reading(many_small, 16), len(many_small), reading(many_large, 16), len(many_large)) < 3
