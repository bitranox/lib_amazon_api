"""Every example in README.md and the docs pages it links, run against local fake servers.

The examples are collected from ``DOCUMENTS`` in that order, so each python block keeps the
position ``_PYTHON_OUTPUT`` pairs it with. The Quick Start's ``.env`` lines become a real ``.env``
file in the start directory, so the Python examples load their settings through every
configuration layer, as a reader's would. The one
change made to the example code is the endpoint: ``create_transport(settings)`` and
``create_document_transfer(settings)`` get the fake servers' URLs as overrides (production
endpoints are not configuration keys, see config.py).
The command lines run through the CLI entry point with a transport factory that does the same.
The ``uv`` installation lines are the only lines not run.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import runpy
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import rtoml
from pydantic import BaseModel
from sp_api_fakes import FakeClock, FakeServer, Recorded, Reply, running_server

from lib_amazon_api import __init__conf__
from lib_amazon_api.adapters.rate_limiter import RateLimiter
from lib_amazon_api.cli import EXIT_YES, CliEnvironment, main
from lib_amazon_api.composition import TransportOverrides, create_transport
from lib_amazon_api.config import AmazonSettings, get_config, load_settings, settings_from_section
from lib_amazon_api.domain import Region

if TYPE_CHECKING:
    from collections.abc import Iterator

    from lib_amazon_api.adapters.sp_api_transport import SpApiTransport

_ROOT = Path(__file__).resolve().parent.parent
#: The pages whose examples run, in reading order. Named one by one, never globbed: the order
#: decides which python block each ``_PYTHON_OUTPUT`` entry belongs to.
DOCUMENTS = (
    _ROOT / "README.md",
    _ROOT / "docs" / "configuration.md",
    _ROOT / "docs" / "finding-your-seller-id.md",
    _ROOT / "docs" / "calling-an-api.md",
    _ROOT / "docs" / "request-validation.md",
    _ROOT / "docs" / "restricted-data-tokens.md",
    _ROOT / "docs" / "documents.md",
    _ROOT / "docs" / "document-models.md",
    _ROOT / "docs" / "command-line.md",
    _ROOT / "docs" / "integration-tests.md",
)
_BLOCK = re.compile(r"^```(\w+)\n(.*?)^```", re.MULTILINE | re.DOTALL)
_ENV_LINE = re.compile(r"^AMAZON__\w+=.*$", re.MULTILINE)
_TRANSPORT_CALL = "create_transport(settings)"
_TRANSFER_CALL = "create_document_transfer(settings)"
_COMMAND = "lib-amazon-api"
SKU = "SKU-1"
SALES_REPORT = json.dumps(
    {
        "reportSpecification": {"reportType": "GET_SALES_AND_TRAFFIC_REPORT", "marketplaceIds": ["A1PA6795UKMFR9"]},
        "salesAndTrafficByAsin": [
            {"parentAsin": "B000TEST00", "childAsin": "B000TEST01", "salesByAsin": {"unitsOrdered": 3}},
            {"parentAsin": "B000TEST00", "childAsin": "B000TEST02", "salesByAsin": {"unitsOrdered": 5}},
        ],
    }
).encode()
_ENV_PREFIX = "LIB_AMAZON_API___"


def _blocks(language: str) -> list[str]:
    return [body for page in DOCUMENTS for found, body in _BLOCK.findall(page.read_text(encoding="utf-8")) if found == language]


@pytest.mark.os_agnostic
def test_every_docs_page_with_examples_is_collected() -> None:
    # A page left out of DOCUMENTS would have its examples skipped without a failure. The pages
    # outside it hold install commands and a pyproject.toml snippet, which these tests do not run.
    uncollected = {page.name for page in (_ROOT / "docs").glob("*.md") if page not in DOCUMENTS}
    examples = {
        page
        for page in uncollected
        for found, body in _BLOCK.findall((_ROOT / "docs" / page).read_text(encoding="utf-8"))
        if found == "python"
        or (found == "toml" and "[amazon" in body)
        or (found == "bash" and any(line.startswith(_COMMAND + " ") or _ENV_LINE.match(line) for line in body.splitlines()))
    }

    assert all(page.is_file() for page in DOCUMENTS)
    assert examples == set()


#: Where the README's links to files of this repository point: README.md is the PyPI long
#: description, and PyPI resolves a relative link under its own project page, where it is a 404.
_REPO_FILE_URL = "https://github.com/bitranox/lib_amazon_api/blob/main/"
_MARKDOWN_LINK = re.compile(r"\]\(([^)\s]+)\)")


@pytest.mark.os_agnostic
def test_every_readme_link_works_on_pypi_and_names_a_file_of_the_repo() -> None:
    targets = _MARKDOWN_LINK.findall((_ROOT / "README.md").read_text(encoding="utf-8"))
    relative = [target for target in targets if not target.startswith(("https://", "#"))]
    repo_files = [target.removeprefix(_REPO_FILE_URL).partition("#")[0] for target in targets if target.startswith(_REPO_FILE_URL)]

    assert relative == []
    assert repo_files, "the README links no file of the repository"
    assert [name for name in repo_files if not (_ROOT / name).is_file()] == []


def _json(body: object) -> Reply:
    return Reply(body=json.dumps(body).encode())


class AmazonAndStorage:
    """One fake for the SP-API, Login with Amazon and the document storage, routed by path."""

    def __init__(self) -> None:
        self.base = ""
        self.uploaded = b""

    def __call__(self, request: Recorded) -> Reply:
        route = (request.method, request.path)
        if route == ("PUT", "/storage/upload"):
            self.uploaded = request.body
            return Reply(body=b"")
        if route == ("GET", "/catalog/2022-04-01/items"):
            return self._search_page(dict(request.query))
        return self._answers().get(route, Reply(status=404, body=b'{"errors": [{"code": "NotFound", "message": "Resource not found."}]}'))

    def _search_page(self, query: dict[str, str]) -> Reply:
        if query.get("pageToken") == "PAGE2":
            return _json({"numberOfResults": 2, "items": [{"asin": "B000TEST02"}]})
        return _json({"numberOfResults": 2, "pagination": {"nextToken": "PAGE2"}, "items": [{"asin": "B000TEST01", "summaries": [{"itemName": "Test item"}]}]})

    def _answers(self) -> dict[tuple[str, str], Reply]:
        participations = [
            {"marketplace": {"id": "A1PA6795UKMFR9", "countryCode": "DE"}, "participation": {"isParticipating": True}},
            {"marketplace": {"id": "A13V1IB3VIYZZH", "countryCode": "FR"}, "participation": {"isParticipating": False}},
        ]
        return {
            ("POST", "/auth/o2/token"): _json({"access_token": "Atza|lwa-token", "token_type": "bearer", "expires_in": 3600}),
            ("POST", "/tokens/2021-03-01/restrictedDataToken"): _json({"restrictedDataToken": "Atz.sprdt|rdt", "expiresIn": 3600}),
            ("GET", "/sellers/v1/marketplaceParticipations"): _json({"payload": participations}),
            ("GET", "/catalog/2022-04-01/items/B000TEST01"): _json({"asin": "B000TEST01"}),
            ("GET", f"/listings/2021-08-01/items/A2EXAMPLESELLER/{SKU}"): _json(
                {"sku": SKU, "summaries": [{"marketplaceId": "A1PA6795UKMFR9", "asin": "B000TEST01"}]}
            ),
            ("GET", "/orders/v0/orders/123-1234567-1234567"): _json({"payload": {"AmazonOrderId": "123-1234567-1234567"}}),
            # Finding your seller id: an order, the offers on its ASIN (another seller's first), and a
            # listings search that answers only for the seller the credentials belong to.
            ("GET", "/orders/2026-01-01/orders"): _json({"orders": [{"orderId": "123-1234567-1234567", "orderItems": [{"product": {"asin": "B000TEST01"}}]}]}),
            ("GET", "/products/pricing/v0/items/B000TEST01/offers"): _json(
                {"payload": {"ASIN": "B000TEST01", "Offers": [{"SellerId": "A3OTHERSELLER"}, {"SellerId": "A2EXAMPLESELLER"}]}}
            ),
            ("GET", "/listings/2021-08-01/items/A2EXAMPLESELLER"): _json({"numberOfResults": 1, "items": []}),
            ("POST", "/feeds/2021-06-30/documents"): _json({"feedDocumentId": "FEED-DOC-1", "url": self.base + "/storage/upload"}),
            ("POST", "/feeds/2021-06-30/feeds"): _json({"feedId": "FEED-1"}),
            ("GET", "/reports/2021-06-30/documents/amzn1.spdoc.1.4.eu.EXAMPLE"): _json(
                {"reportDocumentId": "amzn1.spdoc.1.4.eu.EXAMPLE", "url": self.base + "/storage/report"}
            ),
            ("GET", "/storage/report"): Reply(body=b"sku\tprice\nSKU-1\t9.99\n", content_type="text/plain; charset=UTF-8"),
            ("GET", "/reports/2021-06-30/documents/amzn1.spdoc.1.4.eu.SALES"): _json(
                {"reportDocumentId": "amzn1.spdoc.1.4.eu.SALES", "url": self.base + "/storage/sales", "compressionAlgorithm": "GZIP"}
            ),
            ("GET", "/storage/sales"): Reply(body=gzip.compress(SALES_REPORT), content_type="application/json; charset=UTF-8"),
        }


@pytest.fixture
def amazon() -> Iterator[tuple[FakeServer, AmazonAndStorage]]:
    fake = AmazonAndStorage()
    with running_server(fake) as server:
        fake.base = server.url
        yield server, fake


@pytest.fixture
def readers_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A start directory holding the Quick Start's ``.env``, with every other configuration layer empty."""
    for name in ("XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "XDG_CACHE_HOME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path / "isolated" / name.lower()))
    for name in ("LIB_LAYERED_CONFIG_ETC", "LIB_LAYERED_CONFIG_MAC_APP_ROOT", "LIB_LAYERED_CONFIG_MAC_HOME_ROOT"):
        monkeypatch.setenv(name, str(tmp_path / "isolated" / name.lower()))
    # The environment layer outranks the .env: a variable the developer exported would win.
    for name in [name for name in os.environ if name.startswith(_ENV_PREFIX)]:
        monkeypatch.delenv(name)
    (env_lines,) = [found for block in _blocks("bash") if (found := _ENV_LINE.findall(block))]
    (tmp_path / ".env").write_text("\n".join(env_lines) + "\n", encoding="utf-8")
    (tmp_path / "listings.json").write_text('{"header": {}, "messages": []}', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    get_config.cache_clear()  # the layers are read once per start directory and process
    yield tmp_path
    get_config.cache_clear()


def _overrides(server: FakeServer) -> TransportOverrides:
    clock = FakeClock()
    return TransportOverrides(endpoint=server.url, lwa_url=server.url + "/auth/o2/token", clock=clock, limiter=RateLimiter(clock=clock))


@pytest.fixture
def developer_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """A shell that exported its own settings, as a developer trying the library has."""
    monkeypatch.setenv(f"{_ENV_PREFIX}AMAZON__SELLER_ID", "OTHERSELLER")
    monkeypatch.setenv(f"{_ENV_PREFIX}AMAZON__REGION", "FE")


@pytest.mark.os_agnostic
def test_the_readme_dotenv_block_is_not_outranked_by_the_developer_s_shell(developer_shell: None, readers_directory: Path) -> None:
    settings = load_settings()

    assert (settings.region, settings.seller_id) == (Region.EU, "A2EXAMPLESELLER")


@pytest.mark.os_agnostic
def test_the_readme_dotenv_block_gives_complete_settings(readers_directory: Path) -> None:
    settings = load_settings()

    assert (settings.region, [item.code for item in settings.marketplace_ids], settings.seller_id) == (Region.EU, ["DE", "FR"], "A2EXAMPLESELLER")
    assert settings.credentials().client_id == "amzn1.application-oa2-client.example"


@pytest.mark.os_agnostic
def test_the_readme_toml_block_is_a_valid_configuration() -> None:
    (block,) = _blocks("toml")
    data: dict[str, Any] = rtoml.loads(block)

    settings = settings_from_section(data["amazon"])

    assert settings.model_dump(include={"region", "sandbox", "application"}) == {"region": Region.EU, "sandbox": False, "application": "my-tool/1.0"}
    # Every key of every sub-section is shown, so the block documents the whole section.
    sections = {name: set(type(section).model_fields) for name in AmazonSettings.model_fields if isinstance(section := getattr(settings, name), BaseModel)}
    assert {name: set(data["amazon"][name]) for name in sections} == sections
    # Each sub-section shows the defaults, so the block also documents what an unset key means.
    defaults = AmazonSettings()
    assert {name: getattr(settings, name) for name in sections} == {name: getattr(defaults, name) for name in sections}


_PYTHON_OUTPUT = [
    "DE True\nFR False\n",
    "2 rate=0.5 burst=30\n",
    "your seller id: A2EXAMPLESELLER\n",
    "B000TEST01\nB000TEST02\n404 ['NotFound']\n",
    "searchCatalogItems: 'marketplaceIds' must hold at most 1 item (maxItems 1 in the model)\nsearchCatalogItems 'marketplaceIds' maxItems 1\n",
    "FEED-1\n21 bytes\nUTF-8\n",
    "SellerSalesAndTrafficReport\nsales_and_traffic_by_asin B000TEST01 3\nsales_and_traffic_by_asin B000TEST02 5\n2 rows\n",
    "ORDER_CHANGE True OrderChangeNotification\n2026-01-02 03:04:05+00:00\nFalse {'x': 1}\n",
    "FEED-DOC-1 FEED-1\nJSON_LISTINGS_FEED: MessagesDelete.sku must be at least 1 character long (minLength 1 in the model)\n",
]
# The settings example changes settings in code and the notification example parses a message
# body: neither calls an API.
_WITHOUT_TRANSPORT = {1, 7}


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    "index",
    range(len(_PYTHON_OUTPUT)),
    ids=[
        "quick-start",
        "settings-in-code",
        "finding-the-seller-id",
        "calling-an-api",
        "request-validation",
        "documents",
        "json-reports",
        "notifications",
        "listings-feeds",
    ],
)
def test_each_readme_python_example_runs_and_prints_what_it_should(
    index: int, amazon: tuple[FakeServer, AmazonAndStorage], readers_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server, fake = amazon
    blocks = _blocks("python")
    assert len(blocks) == len(_PYTHON_OUTPUT)
    code = blocks[index]
    assert code.count(_TRANSPORT_CALL) == (0 if index in _WITHOUT_TRANSPORT else 1)

    script = readers_directory / f"readme_example_{index}.py"
    local = code.replace(_TRANSPORT_CALL, "create_transport(settings, overrides=README_OVERRIDES)")
    script.write_text(local.replace(_TRANSFER_CALL, "create_document_transfer(settings, overrides=README_OVERRIDES)"), encoding="utf-8")
    runpy.run_path(str(script), init_globals={"README_OVERRIDES": _overrides(server)})

    assert capsys.readouterr().out == _PYTHON_OUTPUT[index]
    if index == 2:
        # Every seller found on the offers was tried; only the own one answered (the printed line).
        searched = [request.path for request in server.requests if request.path.startswith("/listings/2021-08-01/items/")]
        assert searched == ["/listings/2021-08-01/items/A2EXAMPLESELLER", "/listings/2021-08-01/items/A3OTHERSELLER"]
    if index == 5:
        assert fake.uploaded == (readers_directory / "listings.json").read_bytes()
        assert (readers_directory / "report.tsv").read_bytes() == b"sku\tprice\nSKU-1\t9.99\n"
    if index == 8:
        assert json.loads(fake.uploaded) == {
            "header": {"sellerId": "A2EXAMPLESELLER", "version": "2.0"},
            "messages": [{"messageId": 1, "sku": "SKU-1", "operationType": "DELETE"}, {"messageId": 2, "sku": "SKU-2", "operationType": "DELETE"}],
        }
        # The refused feed created no feed document.
        assert [request.path for request in server.requests].count("/feeds/2021-06-30/documents") == 1


def _command_lines() -> list[list[str]]:
    lines = [line for block in _blocks("bash") for line in block.splitlines() if line.startswith(_COMMAND + " ")]
    return [shlex.split(line, comments=True) for line in lines]


@pytest.mark.os_agnostic
def test_every_readme_command_line_answers_yes(
    amazon: tuple[FakeServer, AmazonAndStorage], readers_directory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server, _ = amazon

    def transports(settings: AmazonSettings) -> SpApiTransport:
        return create_transport(settings, overrides=_overrides(server))

    lines = _command_lines()
    assert len(lines) == 7
    for argv in lines:
        code = main(argv[1:], environment=CliEnvironment(transports=transports))
        captured = capsys.readouterr()
        assert (argv, code) == (argv, EXIT_YES), captured.err
        assert "error" not in captured.err
    assert __init__conf__.shell_command.replace("_", "-") == _COMMAND
