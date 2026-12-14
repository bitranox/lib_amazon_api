"""The SP-API commands through the CLI entry point, against local fake servers.

``main`` gets a :class:`CliEnvironment` whose settings are fixed and whose transport points at
the fakes; everything else (option parsing, the generated clients, the transport, rendering,
exit codes) is the production path.
"""

from __future__ import annotations

import gc
import importlib
import json
import warnings
from typing import TYPE_CHECKING, Any

import pytest
from generator_harness import RecordingTransport
from sp_api_fakes import FakeClock, FakeServer, Recorded, Reply, local_overrides, make_settings, running_server

from lib_amazon_api.apis import api_names
from lib_amazon_api.cli import EXIT_ERROR, EXIT_NO, EXIT_YES, CliEnvironment, main
from lib_amazon_api.commands import CommandError, CommandParam, call_operation
from lib_amazon_api.composition import create_transport

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from lib_amazon_api.adapters.sp_api_transport import SpApiTransport
    from lib_amazon_api.config import AmazonSettings

PARTICIPATIONS = {
    "payload": [
        {"marketplace": {"id": "A1PA6795UKMFR9", "name": "Amazon.de", "countryCode": "DE"}, "participation": {"isParticipating": True}, "storeName": "Shop"},
        {"marketplace": {"id": "A13V1IB3VIYZZH", "name": "Amazon.fr", "countryCode": "FR"}, "participation": {"isParticipating": False}},
    ]
}
LISTING = {"sku": "SKU-1", "summaries": [{"marketplaceId": "A1PA6795UKMFR9", "asin": "B000TEST01", "itemName": "Test item"}]}
SEARCH = {"numberOfResults": 1, "items": [{"asin": "B000TEST01", "summaries": [{"marketplaceId": "A1PA6795UKMFR9", "itemName": "Test item"}]}]}


Answers = dict[str, "Reply | Callable[[Recorded], Reply]"]
"""Each path's answer: a fixed reply, or a function of the request for answers that depend on the query."""


class SpApi:
    """Answers each path from a table; an unknown path gets 404 with Amazon's error shape."""

    def __init__(self, answers: Answers) -> None:
        self.answers = answers

    def __call__(self, request: Recorded) -> Reply:
        if request.path == "/auth/o2/token":
            return Reply(body=b'{"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}')
        if request.path == "/tokens/2021-03-01/restrictedDataToken":
            return Reply(body=b'{"restrictedDataToken": "Atz.sprdt|rdt", "expiresIn": 3600}')
        answer = self.answers.get(request.path, Reply(status=404, body=b'{"errors": [{"code": "NotFound", "message": "Resource not found."}]}'))
        return answer if isinstance(answer, Reply) else answer(request)


def _json(body: object) -> Reply:
    return Reply(body=json.dumps(body).encode())


@pytest.fixture
def answers() -> Answers:
    return {
        "/sellers/v1/marketplaceParticipations": _json(PARTICIPATIONS),
        "/listings/2021-08-01/items/SELLER1/SKU-1": _json(LISTING),
        "/catalog/2022-04-01/items": _json(SEARCH),
        "/catalog/2022-04-01/items/B000TEST01": _json({"asin": "B000TEST01"}),
        "/feeds/2021-06-30/documents": _json({"feedDocumentId": "FEED-1", "url": "https://storage.example/upload"}),
        "/orders/v0/orders/123-1234567-1234567/address": _json({"payload": {"AmazonOrderId": "123-1234567-1234567"}}),
    }


@pytest.fixture
def sp(answers: Answers) -> Iterator[FakeServer]:
    with running_server(SpApi(answers)) as server:
        yield server


def _environment(sp: FakeServer, **changes: Any) -> CliEnvironment:
    settings = make_settings(**({"seller_id": "SELLER1", "marketplace_ids": ["DE"]} | changes))

    def transports(chosen: AmazonSettings) -> SpApiTransport:
        return create_transport(chosen, overrides=local_overrides(sp, sp, FakeClock()))

    supply: Callable[[], AmazonSettings] = lambda: settings  # noqa: E731 - the environment takes a callable
    return CliEnvironment(settings=supply, transports=transports)


def _run(sp: FakeServer, args: list[str], capsys: pytest.CaptureFixture[str], **changes: Any) -> tuple[int, str, str]:
    code = main(["--no-traceback", *args], environment=_environment(sp, **changes))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _calls(sp: FakeServer) -> list[Recorded]:
    return [request for request in sp.requests if request.path not in {"/auth/o2/token", "/tokens/2021-03-01/restrictedDataToken"}]


@pytest.mark.os_agnostic
def test_health_lists_the_marketplaces_and_answers_yes(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _run(sp, ["health"], capsys)

    assert (code, err) == (EXIT_YES, "")
    assert out.splitlines() == ["A1PA6795UKMFR9  DE  Amazon.de  participating", "A13V1IB3VIYZZH  FR  Amazon.fr  not participating"]


@pytest.mark.os_agnostic
def test_a_command_closes_its_transport(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    gc.collect()  # what earlier tests in this process left behind is not this test's
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        _run(sp, ["health"], capsys)
        gc.collect()

    assert [str(warning.message) for warning in caught if issubclass(warning.category, ResourceWarning)] == []


@pytest.mark.os_agnostic
def test_health_as_json_is_one_envelope(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(sp, ["health", "--json"], capsys)

    envelope = json.loads(out)
    assert code == EXIT_YES
    assert (envelope["ok"], envelope["command"], envelope["skipped"]) == (True, "health", [])
    assert envelope["data"][0] == {
        "marketplace_id": "A1PA6795UKMFR9",
        "name": "Amazon.de",
        "country_code": "DE",
        "participating": True,
        "store_name": "Shop",
    }


@pytest.mark.os_agnostic
def test_health_answers_no_when_no_marketplace_participates(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/sellers/v1/marketplaceParticipations"] = _json({"payload": [PARTICIPATIONS["payload"][1]]})

    code, _, _ = _run(sp, ["health"], capsys)

    assert code == EXIT_NO


@pytest.mark.os_agnostic
def test_a_failed_call_is_one_stderr_line_and_exit_2(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/sellers/v1/marketplaceParticipations"] = Reply(status=400, body=b'{"errors": [{"code": "InvalidInput", "message": "Bad."}]}')

    code, out, err = _run(sp, ["health"], capsys)

    assert (code, out) == (EXIT_ERROR, "")
    assert err.splitlines() == ["error: ApiError: getMarketplaceParticipations answered HTTP 400: InvalidInput: Bad."]


@pytest.mark.os_agnostic
def test_a_failed_call_with_json_is_an_envelope_with_the_error(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/sellers/v1/marketplaceParticipations"] = Reply(status=403, body=b'{"errors": [{"code": "Unauthorized", "message": "Denied."}]}')

    code, out, _ = _run(sp, ["health", "--json"], capsys)

    envelope = json.loads(out)
    assert code == EXIT_ERROR
    assert (envelope["ok"], envelope["data"], envelope["error"]["type"], envelope["error"]["status"]) == (False, None, "AuthenticationError", 403)
    assert envelope["error"]["message"].startswith("getMarketplaceParticipations answered HTTP 403 twice, the second time with a fresh token; possible causes")
    assert envelope["error"]["message"].endswith("Amazon's answer: Unauthorized: Denied.")


@pytest.mark.os_agnostic
def test_health_without_a_refresh_token_is_an_envelope_and_exit_2(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _run(sp, ["health", "--json"], capsys, refresh_token="")

    envelope = json.loads(out)
    assert (code, envelope["ok"], envelope["error"]["type"]) == (EXIT_ERROR, False, "ConfigurationError")
    assert "refresh_token must be set" in envelope["error"]["message"]
    assert err == ""


@pytest.mark.os_agnostic
def test_call_reaches_any_operation_and_converts_each_value(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(
        sp, ["call", "catalog_items_2022_04_01", "getCatalogItem", "-p", "asin=B000TEST01", "-p", "marketplace_ids=A1PA6795UKMFR9,A13V1IB3VIYZZH"], capsys
    )

    (request,) = _calls(sp)
    assert code == EXIT_YES
    assert request.path == "/catalog/2022-04-01/items/B000TEST01"
    assert ("marketplaceIds", "A1PA6795UKMFR9,A13V1IB3VIYZZH") in request.query
    assert json.loads(out) == {"asin": "B000TEST01"}


@pytest.mark.os_agnostic
def test_call_takes_the_method_name_and_a_json_body(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(sp, ["call", "feeds_2021_06_30", "create_feed_document", "-p", 'body={"contentType": "text/plain"}', "--json"], capsys)

    (request,) = _calls(sp)
    assert code == EXIT_YES
    assert json.loads(request.body) == {"contentType": "text/plain"}
    assert json.loads(out)["data"] == {"feedDocumentId": "FEED-1", "url": "https://storage.example/upload"}


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["call", "no_such_api", "getThing"], "unknown api 'no_such_api'"),
        (["call", "../composition", "getThing"], "unknown api '../composition'"),
        (["call", "orders_v0", "getNothing"], "unknown operation 'getNothing'"),
        (
            ["call", "shipping_v2", "linkCarrierAccount"],
            "operation 'linkCarrierAccount' has one method per HTTP method; name one of: link_carrier_account_post, link_carrier_account_put",
        ),
        (["call", "catalog_items_2022_04_01", "getCatalogItem", "-p", "colour=red"], "unknown parameter 'colour' for get_catalog_item"),
        (["call", "catalog_items_2022_04_01", "searchCatalogItems", "-p", "marketplace_ids=X", "-p", "page_size=many"], "'many' is not a valid int"),
        (["call", "catalog_items_2022_04_01", "getCatalogItem", "-p", "asin=B000TEST01"], "missing required keyword argument 'marketplace_ids'"),
        (["call", "catalog_items_2022_04_01", "searchCatalogItems", "-p", "marketplace_ids=X", "-p", "page_size=1_0"], "'1_0' is not a number as JSON writes"),
        (["call", "catalog_items_2022_04_01", "searchCatalogItems", "-p", "marketplace_ids=X", "-p", "page_size=+5"], "'+5' is not a number as JSON writes"),
        (["call", "catalog_items_2022_04_01", "searchCatalogItems", "-p", "marketplace_ids=X", "-p", "page_size=007"], "'007' is not a number as JSON writes"),
        (["call", "supply_sources_2020_07_01", "getSupplySources", "-p", "page_size=NaN"], "a number parameter must be finite"),
        (["call", "supply_sources_2020_07_01", "getSupplySources", "-p", "page_size=Infinity"], "a number parameter must be finite"),
    ],
    ids=[
        "unknown-api",
        "path-like-api",
        "unknown-operation",
        "operation-with-two-methods",
        "unknown-parameter",
        "wrong-type",
        "missing-required",
        "underscore-number",
        "plus-number",
        "leading-zero-number",
        "nan-number",
        "infinite-number",
    ],
)
def test_call_refuses_bad_input_before_anything_is_sent(sp: FakeServer, capsys: pytest.CaptureFixture[str], args: list[str], message: str) -> None:
    code, out, err = _run(sp, [*args, "--json"], capsys)

    envelope = json.loads(out)
    assert code == EXIT_ERROR
    assert envelope["error"]["type"] == "CommandError"
    assert message in envelope["error"]["message"]
    assert err == ""
    assert _calls(sp) == []


def _fulfillment_order(**changes: Any) -> str:
    """Return a createFulfillmentOrder body as JSON; ``changes`` replace or add top-level keys."""
    address = {"name": "A", "addressLine1": "Street 1", "postalCode": "10115", "countryCode": "DE"}
    item = {"sellerSku": "SKU-1", "sellerFulfillmentOrderItemId": "1", "quantity": 1}
    body: dict[str, Any] = {
        "sellerFulfillmentOrderId": "O-1",
        "displayableOrderId": "O-1",
        "displayableOrderDate": "2026-01-01T00:00:00Z",
        "displayableOrderComment": "Thank you",
        "shippingSpeedCategory": "Standard",
        "destinationAddress": address,
        "items": [item],
    }
    return json.dumps(body | changes)


_FULFILLMENT_ORDER = ["call", "fulfillment_outbound_2020_07_01", "createFulfillmentOrder", "-p"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            _fulfillment_order(destinationAddress={"name": "A", "addressLine1": "S", "postalCode": "1", "countryCode": "DE", "postCode": "1"}),
            "Address.postCode is an unknown field in a request body",
        ),
        (
            _fulfillment_order(featureConstraints=[{"featureName": "BLANK_BOX", "featureFulfillmentPolicy": "Sometimes"}]),
            "FeatureSettings.feature_fulfillment_policy: 'Sometimes' is not a value of FeatureSettingsFeatureFulfillmentPolicy in a request body",
        ),
    ],
    ids=["unknown-field", "unknown-enum-value"],
)
def test_call_refuses_a_shared_model_in_a_body_with_an_unknown_field_or_enum_value(
    sp: FakeServer, capsys: pytest.CaptureFixture[str], body: str, message: str
) -> None:
    code, out, err = _run(sp, [*_FULFILLMENT_ORDER, f"body={body}", "--json"], capsys)

    envelope = json.loads(out)
    assert code == EXIT_ERROR
    assert (envelope["error"]["type"], envelope["error"]["message"]) == ("CommandError", message)
    assert err == ""
    assert _calls(sp) == []


@pytest.mark.os_agnostic
def test_call_sends_a_body_whose_shared_models_hold_known_fields_and_values(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/fba/outbound/2020-07-01/fulfillmentOrders"] = _json({})
    body = _fulfillment_order(featureConstraints=[{"featureName": "BLANK_BOX", "featureFulfillmentPolicy": "Required"}])

    code, _, _ = _run(sp, [*_FULFILLMENT_ORDER, f"body={body}", "--json"], capsys)

    (request,) = _calls(sp)
    assert code == EXIT_YES
    assert json.loads(request.body)["featureConstraints"] == [{"featureName": "BLANK_BOX", "featureFulfillmentPolicy": "Required"}]


@pytest.mark.os_agnostic
def test_call_without_name_equals_value_is_a_usage_error(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = _run(sp, ["call", "orders_v0", "getOrder", "-p", "order_id"], capsys)

    assert code == EXIT_ERROR
    assert "is not NAME=VALUE" in err


@pytest.mark.os_agnostic
def test_a_deprecation_warning_goes_to_stderr_and_stdout_stays_json(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _run(sp, ["call", "orders_v0", "getOrderAddress", "-p", "order_id=123-1234567-1234567", "--json"], capsys)

    assert code == EXIT_YES
    assert json.loads(out)["data"] == {"payload": {"AmazonOrderId": "123-1234567-1234567"}}
    assert err == "warning: getOrderAddress is deprecated in the model\n"


@pytest.mark.os_agnostic
def test_asin_for_sku_prints_the_asin_per_marketplace(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(sp, ["asin-for-sku", "SKU-1"], capsys)

    (request,) = _calls(sp)
    assert code == EXIT_YES
    assert out == "A1PA6795UKMFR9  B000TEST01  Test item\n"
    assert ("marketplaceIds", "A1PA6795UKMFR9") in request.query
    assert ("includedData", "summaries") in request.query


@pytest.mark.os_agnostic
def test_asin_for_sku_asks_each_marketplace_of_the_option_on_its_own(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    _run(sp, ["asin-for-sku", "SKU-1", "-m", "FR", "-m", "A1PA6795UKMFR9", "-m", "DE"], capsys)

    sent = [dict(request.query)["marketplaceIds"] for request in _calls(sp)]
    assert sent == ["A13V1IB3VIYZZH", "A1PA6795UKMFR9"]


@pytest.mark.os_agnostic
def test_a_sku_unknown_in_one_marketplace_still_answers_for_the_other(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    def answer(request: Recorded) -> Reply:
        if dict(request.query).get("marketplaceIds") == "A13V1IB3VIYZZH":
            return Reply(status=404, body=b'{"errors": [{"code": "NOT_FOUND", "message": "not listed"}]}')
        return _json(LISTING)

    answers["/listings/2021-08-01/items/SELLER1/SKU-1"] = answer
    code, out, _ = _run(sp, ["asin-for-sku", "SKU-1", "-m", "FR", "-m", "DE"], capsys)

    assert (code, out) == (EXIT_YES, "A1PA6795UKMFR9  B000TEST01  Test item\n")


@pytest.mark.os_agnostic
@pytest.mark.parametrize("status", [400, 500])
def test_a_sku_failing_otherwise_in_one_marketplace_is_an_error_not_a_partial_answer(
    answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str], status: int
) -> None:
    def answer(request: Recorded) -> Reply:
        if dict(request.query).get("marketplaceIds") == "A13V1IB3VIYZZH":
            return Reply(status=404, body=b'{"errors": [{"code": "NOT_FOUND", "message": "not listed"}]}')
        return Reply(status=status, body=b'{"errors": [{"code": "InvalidInput", "message": "refused"}]}')

    answers["/listings/2021-08-01/items/SELLER1/SKU-1"] = answer
    code, out, _ = _run(sp, ["asin-for-sku", "SKU-1", "-m", "FR", "-m", "DE", "--json"], capsys)

    envelope = json.loads(out)
    assert code == EXIT_ERROR
    assert (envelope["ok"], envelope["data"], envelope["error"]["type"], envelope["error"]["status"]) == (False, None, "ApiError", status)


@pytest.mark.os_agnostic
def test_a_sku_unknown_in_every_marketplace_says_so_to_a_person(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _run(sp, ["asin-for-sku", "SKU-404", "-m", "FR", "-m", "DE"], capsys)

    assert (code, out, err) == (EXIT_NO, "no listing with SKU SKU-404\n", "")
    assert len(_calls(sp)) == 2


@pytest.mark.os_agnostic
def test_an_unknown_sku_answers_no(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(sp, ["asin-for-sku", "SKU-404", "--json"], capsys)

    assert code == EXIT_NO
    assert json.loads(out) == {"ok": True, "command": "asin-for-sku", "data": None, "skipped": []}


@pytest.mark.os_agnostic
def test_a_listing_without_an_asin_answers_no(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/listings/2021-08-01/items/SELLER1/SKU-1"] = _json({"sku": "SKU-1", "summaries": [{"marketplaceId": "A1PA6795UKMFR9"}]})

    code, out, _ = _run(sp, ["asin-for-sku", "SKU-1"], capsys)

    assert (code, out) == (EXIT_NO, "A1PA6795UKMFR9  (no ASIN yet)\n")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"seller_id": ""}, "error: ConfigurationError: [amazon] seller_id must be set for asin-for-sku"),
        ({"marketplace_ids": []}, "error: ConfigurationError: no marketplace: pass --marketplace or set [amazon] marketplace_ids"),
    ],
    ids=["no-seller-id", "no-marketplace"],
)
def test_asin_for_sku_needs_a_seller_id_and_a_marketplace(sp: FakeServer, capsys: pytest.CaptureFixture[str], changes: dict[str, Any], message: str) -> None:
    code, _, err = _run(sp, ["asin-for-sku", "SKU-1"], capsys, **changes)

    assert (code, err) == (EXIT_ERROR, message + "\n")
    assert _calls(sp) == []


@pytest.mark.os_agnostic
def test_a_failed_call_prints_one_line_even_with_traceback(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["--traceback", "call", "catalog_items_2022_04_01", "get_catalog_item", "-p", "asin=B000UNKNOWN", "-p", "marketplace_ids=A1PA6795UKMFR9"]

    code = main(args, environment=_environment(sp))
    err = capsys.readouterr().err

    assert code == EXIT_ERROR
    assert err == "error: ApiError: getCatalogItem answered HTTP 404: NotFound: Resource not found.\n"


@pytest.mark.os_agnostic
def test_catalog_search_finds_an_item_by_ean(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(sp, ["catalog-search", "--identifier", "4006381333931"], capsys)

    (request,) = _calls(sp)
    assert (code, out) == (EXIT_YES, "A1PA6795UKMFR9  B000TEST01  Test item\n")
    assert {("identifiers", "4006381333931"), ("identifiersType", "EAN"), ("marketplaceIds", "A1PA6795UKMFR9")} <= set(request.query)


class _SearchPerMarketplace(SpApi):
    """Answers searchCatalogItems with a different item in each marketplace, and refuses two at once."""

    def __call__(self, request: Recorded) -> Reply:
        if request.path != "/catalog/2022-04-01/items":
            return super().__call__(request)
        marketplace = dict(request.query)["marketplaceIds"]
        asin = {"A1PA6795UKMFR9": "B000TEST01", "A13V1IB3VIYZZH": "B000TEST02"}.get(marketplace)
        if asin is None:
            return Reply(status=400, body=b'{"errors": [{"code": "InvalidInput", "message": "one marketplace only"}]}')
        summaries = [{"marketplaceId": "ATVPDKIKX0DER", "itemName": "US name"}, {"marketplaceId": marketplace, "itemName": f"Item {asin}"}]
        return _json({"numberOfResults": 1, "items": [{"asin": asin, "summaries": summaries}]})


@pytest.mark.os_agnostic
def test_catalog_search_asks_each_marketplace_on_its_own_and_merges_the_matches(capsys: pytest.CaptureFixture[str]) -> None:
    with running_server(_SearchPerMarketplace({})) as sp:
        code, out, _ = _run(sp, ["catalog-search", "-i", "4006381333931", "--json"], capsys, marketplace_ids=["DE", "FR"])

        assert [dict(request.query)["marketplaceIds"] for request in _calls(sp)] == ["A1PA6795UKMFR9", "A13V1IB3VIYZZH"]
    assert code == EXIT_YES
    assert json.loads(out)["data"] == [
        {"marketplace_id": "A1PA6795UKMFR9", "asin": "B000TEST01", "item_name": "Item B000TEST01"},
        {"marketplace_id": "A13V1IB3VIYZZH", "asin": "B000TEST02", "item_name": "Item B000TEST02"},
    ]


@pytest.mark.os_agnostic
def test_the_json_envelope_escapes_terminal_controls_and_direction_marks_from_the_answer(
    answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]
) -> None:
    # A C1 control sequence introducer (clear the screen) and a right-to-left override in an item name.
    name = f"a{chr(0x9B)}2J{chr(0x202E)}b"
    answers["/catalog/2022-04-01/items"] = _json(
        {"numberOfResults": 1, "items": [{"asin": "B000TEST01", "summaries": [{"marketplaceId": "A1PA6795UKMFR9", "itemName": name}]}]}
    )

    code, out, _ = _run(sp, ["catalog-search", "-i", "4006381333931", "--json"], capsys)

    assert code == EXIT_YES
    assert out.isascii()
    assert "\\u009b2J\\u202eb" in out
    assert json.loads(out)["data"][0]["item_name"] == name


@pytest.mark.os_agnostic
def test_catalog_search_answers_no_when_nothing_matches(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/catalog/2022-04-01/items"] = _json({"numberOfResults": 0, "items": []})

    code, out, _ = _run(sp, ["catalog-search", "-i", "036000291452", "-t", "UPC", "--json"], capsys)

    assert code == EXIT_NO
    assert json.loads(out)["data"] == []
    assert ("identifiersType", "UPC") in _calls(sp)[0].query


@pytest.mark.os_agnostic
def test_catalog_search_refuses_an_unknown_identifier_type(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = _run(sp, ["catalog-search", "-i", "1", "-t", "ean"], capsys)

    assert code == EXIT_ERROR
    assert "'ean' is not one of" in err
    assert _calls(sp) == []


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["asin-for-sku", "SKU-1", "-m", "XX"], "unknown marketplace 'XX'"),
        (["catalog-search", "-i", "4006381333931", "-m", "XX"], "unknown marketplace 'XX'"),
        (["call", "reports_2021_06_30", "getReports", "-p", "created_since=2024-01-01T00:00:00"], "parameter 'created_since'"),
        (["call", "reports_2021_06_30", "getReports", "-p", "created_since=2024-01-01"], "add one, for example"),
        (
            [
                "call",
                "uploads_2020_11_01",
                "createUploadDestinationForResource",
                "-p",
                "resource=a/../b",
                "-p",
                "content_md5=x",
                "-p",
                "marketplace_ids=A1PA6795UKMFR9",
            ],
            "'..' segments",
        ),
        (["asin-for-sku", "..", "-m", "DE"], "'sku' must not be empty, '.' or '..'"),
        (["call", "orders_2026_01_01", "getOrder", "-p", "order_id=.."], "'orderId' must not be empty, '.' or '..'"),
        (["catalog-search", "-i", "111,222"], "'identifiers' values must not hold a comma, got '111,222'"),
        (["catalog-search", "-i", " "], "the identifier must not be empty"),
        (["catalog-search", "-i", "4006381333931", "-m", "US"], "marketplace 'US' is in region NA, not in the configured region EU"),
    ],
    ids=[
        "asin-for-sku-unknown-store",
        "catalog-search-unknown-store",
        "naive-datetime",
        "date-without-time",
        "greedy-path-dot-dot",
        "asin-for-sku-dot-dot",
        "path-dot-dot",
        "catalog-search-comma",
        "catalog-search-empty",
        "catalog-search-foreign-region",
    ],
)
def test_a_bad_value_is_a_command_error_envelope_and_nothing_is_sent(sp: FakeServer, capsys: pytest.CaptureFixture[str], args: list[str], message: str) -> None:
    code, out, err = _run(sp, [*args, "--json"], capsys)

    lines = out.splitlines()
    assert len(lines) == 1, "stdout must hold exactly one JSON envelope"
    envelope = json.loads(lines[0])
    assert code == EXIT_ERROR
    assert (envelope["ok"], envelope["command"], envelope["data"], envelope["error"]["type"]) == (False, args[0], None, "CommandError")
    assert message in envelope["error"]["message"]
    assert err == ""
    assert _calls(sp) == []


_HOSTILE = "\x1b]0;title\x07\x1b[2J\x9b2JWidget"


@pytest.mark.os_agnostic
def test_control_characters_from_an_answer_never_reach_the_terminal(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/catalog/2022-04-01/items"] = _json({"items": [{"asin": "B000TEST01", "summaries": [{"marketplaceId": "A1PA6795UKMFR9", "itemName": _HOSTILE}]}]})
    answers["/catalog/2022-04-01/items/B000TEST01"] = Reply(status=400, body=json.dumps({"errors": [{"code": "InvalidInput", "message": _HOSTILE}]}).encode())

    _, found, _ = _run(sp, ["catalog-search", "-i", "4006381333931"], capsys)
    _, called, _ = _run(sp, ["call", "catalog_items_2022_04_01", "searchCatalogItems", "-p", "identifiers=1", "-p", "marketplace_ids=A1PA6795UKMFR9"], capsys)
    _, _, refused = _run(sp, ["call", "catalog_items_2022_04_01", "getCatalogItem", "-p", "asin=B000TEST01", "-p", "marketplace_ids=A1PA6795UKMFR9"], capsys)

    assert found == "A1PA6795UKMFR9  B000TEST01  ?]0;title??[2J?2JWidget\n"
    assert json.loads(called)["items"][0]["summaries"][0]["itemName"] == _HOSTILE
    assert refused.startswith("error: ApiError: ")
    # The library escapes Amazon's text in the exception message itself, before the CLI sees it.
    assert "\\u001b]0;title\\u0007\\u001b[2J\\u009b2JWidget" in refused
    for text in (found, called, refused):
        assert all(char.isprintable() or char == "\n" for char in text), repr(text)


@pytest.mark.os_agnostic
def test_a_sku_search_sends_the_seller_id(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, _ = _run(sp, ["catalog-search", "-i", "SKU-1", "-t", "SKU"], capsys)

    (request,) = _calls(sp)
    assert code == EXIT_YES
    assert {("identifiersType", "SKU"), ("sellerId", "SELLER1")} <= set(request.query)


@pytest.mark.os_agnostic
def test_a_search_by_another_identifier_sends_no_seller_id(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    _run(sp, ["catalog-search", "-i", "4006381333931"], capsys)

    assert "sellerId" not in dict(_calls(sp)[0].query)


@pytest.mark.os_agnostic
def test_a_sku_search_without_a_seller_id_is_refused_before_sending(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = _run(sp, ["catalog-search", "-i", "SKU-1", "-t", "SKU"], capsys, seller_id="")

    assert (code, err) == (EXIT_ERROR, "error: ConfigurationError: [amazon] seller_id must be set for catalog-search --type SKU\n")
    assert _calls(sp) == []


def _two_pages(request: Recorded) -> Reply:
    second = dict(request.query).get("pageToken") == "PAGE-2"
    asin = "B000TEST02" if second else "B000TEST01"
    page: dict[str, Any] = {"items": [{"asin": asin}]}
    if not second:
        page["pagination"] = {"nextToken": "PAGE-2"}
    return _json(page)


@pytest.mark.os_agnostic
def test_catalog_search_reads_every_page(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/catalog/2022-04-01/items"] = _two_pages

    code, out, _ = _run(sp, ["catalog-search", "-i", "4006381333931", "--json"], capsys)

    assert code == EXIT_YES
    assert [match["asin"] for match in json.loads(out)["data"]] == ["B000TEST01", "B000TEST02"]
    assert [dict(request.query).get("pageToken") for request in _calls(sp)] == [None, "PAGE-2"]


@pytest.mark.os_agnostic
def test_asin_for_sku_names_the_marketplace_it_asked_when_the_summary_names_none(answers: Answers, sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    answers["/listings/2021-08-01/items/SELLER1/SKU-1"] = _json({"sku": "SKU-1", "summaries": [{"asin": "B000TEST01"}]})

    code, out, _ = _run(sp, ["asin-for-sku", "SKU-1", "--json"], capsys)

    assert code == EXIT_YES
    assert json.loads(out)["data"] == [{"marketplace_id": "A1PA6795UKMFR9", "asin": "B000TEST01", "item_name": None}]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["call", "orders_v0", "getOrder", "-p", "order_id"], "Invalid value for --param: 'order_id' is not NAME=VALUE"),
        (["catalog-search", "-i", "1", "--type", "ean"], "Invalid value for '--type' / '-t': 'ean' is not one of"),
        (["catalog-search"], "Missing option '--identifier' / '-i'"),
    ],
    ids=["bad-param", "bad-choice", "missing-option"],
)
def test_a_usage_error_under_json_is_an_envelope_on_stdout(sp: FakeServer, capsys: pytest.CaptureFixture[str], args: list[str], message: str) -> None:
    code, out, err = _run(sp, [*args, "--json"], capsys)

    lines = out.splitlines()
    assert len(lines) == 1, "stdout must hold exactly one JSON envelope"
    envelope = json.loads(lines[0])
    assert code == EXIT_ERROR
    assert (envelope["ok"], envelope["command"], envelope["data"], envelope["skipped"]) == (False, args[0], None, [])
    assert envelope["error"]["type"] in {"BadParameter", "MissingParameter"}
    assert envelope["error"]["message"].startswith(message)
    assert err == ""
    assert _calls(sp) == []


@pytest.mark.os_agnostic
def test_a_usage_error_without_json_stays_click_s_usage_text(sp: FakeServer, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _run(sp, ["catalog-search", "-i", "1", "--type", "ean"], capsys)

    assert (code, out) == (EXIT_ERROR, "")
    assert "Usage:" in err


def _every_method() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for api in api_names():
        client = vars(importlib.import_module(f"lib_amazon_api.apis.{api}.client"))
        classes = [value for name, value in client.items() if name.endswith("Client") and isinstance(value, type)]
        found += sorted((api, name) for cls in classes for name in vars(cls) if not name.startswith(("_", "iter_")))
    return found


@pytest.mark.os_agnostic
def test_call_resolves_the_parameters_of_every_generated_operation() -> None:
    """Each operation's parameter types are read from generated annotations; none may fail to resolve."""
    methods = _every_method()
    unresolved: list[str] = []
    for api, method in methods:
        try:
            call_operation(RecordingTransport(answers=[]), api=api, operation=method, params=[CommandParam(name="_probe", text="")])
        except CommandError as exc:
            if not str(exc).startswith("unknown parameter '_probe' for "):
                unresolved.append(f"{api}.{method}: {exc}")

    assert len(methods) == 394
    assert unresolved == []
