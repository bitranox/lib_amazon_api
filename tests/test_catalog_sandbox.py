"""The generated Catalog Items client end to end, against a local SP-API that answers from the
model's own sandbox examples (``x-amzn-api-sandbox`` static entries).

The fake answers an example only when the request carries exactly that example's parameters on
the wire, so the test checks the generated encoding (names, comma-joined arrays, path escaping)
as well as the decoding, the transport and the error mapping.
"""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from sp_api_fakes import FakeClock, Recorded, Reply, running_server

from lib_amazon_api.adapters.rate_limiter import RateLimiter
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.composition import TransportOverrides, create_transport
from lib_amazon_api.config import AmazonSettings
from lib_amazon_api.domain import ApiError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sp_api_fakes import FakeServer

    from lib_amazon_api.apis.catalog_items_2022_04_01.models import Item, ItemSearchResults

MODEL = Path(__file__).resolve().parent.parent / "spec" / "models" / "catalog-items-api-model" / "catalogItems_2022-04-01.json"
SEARCH_PATH = "/catalog/2022-04-01/items"
ITEM_PREFIX = SEARCH_PATH + "/"
PY_NAMES = {"keywords": "keywords", "marketplaceIds": "marketplace_ids", "includedData": "included_data", "asin": "asin"}


def _examples() -> list[tuple[str, str, dict[str, Any], dict[str, Any]]]:
    document: dict[str, Any] = json.loads(MODEL.read_text(encoding="utf-8"))
    found: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    for item in document["paths"].values():
        for operation in item.values():
            for status, response in operation["responses"].items():
                sandbox: dict[str, Any] = response.get("x-amzn-api-sandbox") or {"static": []}
                found.extend((operation["operationId"], status, entry["request"]["parameters"], entry["response"]) for entry in sandbox["static"])
    return found


EXAMPLES = _examples()


def _wire(value: str | list[str]) -> str:
    return ",".join(value) if isinstance(value, list) else value


def _matches(request: Recorded, operation: str, parameters: dict[str, Any]) -> bool:
    wire = {name: _wire(entry["value"]) for name, entry in parameters.items()}
    if operation == "getCatalogItem":
        if not request.path.startswith(ITEM_PREFIX):
            return False
        asin = urllib.parse.unquote(request.path.removeprefix(ITEM_PREFIX))
        return asin == wire.pop("asin") and dict(request.query) == wire and len(request.query) == len(wire)
    return request.path == SEARCH_PATH and dict(request.query) == wire and len(request.query) == len(wire)


def _answer(request: Recorded) -> Reply:
    for operation, status, parameters, response in EXAMPLES:
        if _matches(request, operation, parameters):
            return Reply(status=int(status), body=json.dumps(response).encode())
    return Reply(status=404, body=b'{"errors":[{"code":"NotFound","message":"no sandbox example matches"}]}')


@pytest.fixture
def catalog() -> Iterator[tuple[CatalogItems20220401Client, FakeServer]]:
    clock = FakeClock()
    token = Reply(body=b'{"access_token":"Atza|sandbox","token_type":"bearer","expires_in":3600}')
    settings = AmazonSettings.model_validate(
        {"client_id": "app", "client_secret": "secret", "refresh_token": "refresh", "region": "NA", "sandbox": True, "token_cache": {"enabled": False}},
    )
    with running_server(lambda _request: token) as lwa, running_server(_answer) as sp:
        overrides = TransportOverrides(endpoint=sp.url, lwa_url=lwa.url, clock=clock, jitter=lambda: 0.0, limiter=RateLimiter(clock=clock, sandbox=True))
        yield CatalogItems20220401Client(sp.owns(create_transport(settings, overrides=overrides))), sp


def _kwargs(parameters: dict[str, Any]) -> dict[str, Any]:
    return {PY_NAMES[name]: entry["value"] for name, entry in parameters.items()}


@pytest.mark.os_agnostic
def test_the_model_has_a_success_and_an_error_example_per_operation() -> None:
    assert sorted((operation, status) for operation, status, _, _ in EXAMPLES) == [
        ("getCatalogItem", "200"),
        ("getCatalogItem", "400"),
        ("searchCatalogItems", "200"),
        ("searchCatalogItems", "400"),
    ]


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("operation", "status", "parameters", "response"),
    [case for case in EXAMPLES if case[1] == "200"],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_each_success_example_round_trips_through_the_generated_client(
    catalog: tuple[CatalogItems20220401Client, FakeServer],
    operation: str,
    status: str,
    parameters: dict[str, Any],
    response: dict[str, Any],
) -> None:
    client, server = catalog

    if operation == "getCatalogItem":
        result: Item | ItemSearchResults = client.get_catalog_item(**_kwargs(parameters))
    else:
        result = client.search_catalog_items(**_kwargs(parameters))

    assert status == "200"
    assert result.model_dump(mode="json", exclude_none=True) == response
    assert server.requests[0].headers["x-amz-access-token"] == "Atza|sandbox"


@pytest.mark.os_agnostic
def test_the_search_error_example_raises_with_amazon_s_errors(catalog: tuple[CatalogItems20220401Client, FakeServer]) -> None:
    client, _ = catalog
    _, _, parameters, response = next(case for case in EXAMPLES if case[:2] == ("searchCatalogItems", "400"))

    with pytest.raises(ApiError) as caught:
        client.search_catalog_items(**_kwargs(parameters))

    assert caught.value.status == 400
    assert [error.code for error in caught.value.errors] == [error["code"] for error in response["errors"]]


@pytest.mark.os_agnostic
def test_iterating_pages_follows_the_example_s_next_token(catalog: tuple[CatalogItems20220401Client, FakeServer]) -> None:
    client, server = catalog
    _, _, parameters, response = next(case for case in EXAMPLES if case[:2] == ("searchCatalogItems", "200"))

    pages = client.iter_search_catalog_items_pages(**_kwargs(parameters))
    first = next(pages)

    assert first.pagination is not None
    assert first.pagination.next_token == response["pagination"]["nextToken"]
    # The second request carries the token, so it no longer matches the example and is refused.
    with pytest.raises(ApiError, match="HTTP 404"):
        next(pages)
    assert dict(server.requests[1].query)["pageToken"] == response["pagination"]["nextToken"]
