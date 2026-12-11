# lib_amazon_api

<!-- Badges -->
[![CI](https://github.com/bitranox/lib_amazon_api/actions/workflows/default_cicd_public.yml/badge.svg)](https://github.com/bitranox/lib_amazon_api/actions/workflows/default_cicd_public.yml)
[![CodeQL](https://github.com/bitranox/lib_amazon_api/actions/workflows/codeql.yml/badge.svg)](https://github.com/bitranox/lib_amazon_api/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Open in Codespaces](https://img.shields.io/badge/Codespaces-Open-blue?logo=github&logoColor=white&style=flat-square)](https://codespaces.new/bitranox/lib_amazon_api?quickstart=1)
[![PyPI](https://img.shields.io/pypi/v/lib_amazon_api.svg)](https://pypi.org/project/lib_amazon_api/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/lib_amazon_api.svg)](https://pypi.org/project/lib_amazon_api/)
[![Code Style: Ruff](https://img.shields.io/badge/Code%20Style-Ruff-46A3FF?logo=ruff&labelColor=000)](https://docs.astral.sh/ruff/)
[![codecov](https://codecov.io/gh/bitranox/lib_amazon_api/graph/badge.svg?token=UFBaUDIgRk)](https://codecov.io/gh/bitranox/lib_amazon_api)
[![Maintainability](https://qlty.sh/badges/041ba2c1-37d6-40bb-85a0-ec5a8a0aca0c/maintainability.svg)](https://qlty.sh/gh/bitranox/projects/lib_amazon_api)
[![security: bandit](https://img.shields.io/badge/security-bandit-yellow.svg)](https://github.com/PyCQA/bandit)

A typed Python client for the whole Amazon Selling Partner API (SP-API), generated from Amazon's own
models.

What it does:

- **Every SP-API model, as typed Python.** One package per model file Amazon publishes (73 of them):
  a client class with one method per operation, keyword parameters a type checker understands, and
  pydantic models for every request and answer.
- **The transport the SP-API needs.** Login with Amazon access tokens, refreshed before they expire
  and shared between processes through a file cache; client-side rate limits per operation and
  selling partner; retries with backoff after a 429, and after a 5xx or a failed connection for an
  idempotent method (a failed token request, before the call is sent, for every method); a hard
  deadline per exchange and one budget for the whole call; typed errors.
- **Restricted Data Tokens without extra code.** An operation that returns buyer names or addresses is
  sent with a Restricted Data Token, requested from the Tokens API when needed and reused until
  shortly before it expires.
- **Feed and report documents in bounded memory.** Uploads and downloads stream in pieces, GZIP
  content is decompressed on the way, and a report file is replaced only once it is complete.
- **Paging done for you.** An operation that pages with a token also has an `iter_<operation>_pages`
  method that follows the token to the last page. Where Amazon's model says the token must be sent
  alone (Reports `getReports`, Feeds `getFeeds`, three A+ Content operations), later pages carry
  only the token and the parameters the model requires.
- **A command line.** `health` checks the credentials, `call` reaches any operation, and
  `asin-for-sku` and `catalog-search` answer two everyday questions; `--json` gives scripts one
  envelope, and the exit code says yes (0), no (1) or error (2).

**Status: in development, not released.** The design is in
[docs/plans/2026-12-10-lib-amazon-api-design.md](docs/plans/2026-12-10-lib-amazon-api-design.md).

## Contents

- [Installation](#installation)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Calling an API](#calling-an-api)
- [Request validation](#request-validation)
- [Restricted Data Tokens](#restricted-data-tokens)
- [Feed and report documents](#feed-and-report-documents)
- [Command line](#command-line)
- [Integration tests](#integration-tests)
- [Architecture](#architecture)
- [Further Documentation](#further-documentation)
- [License](#license)

## Installation

The package is not on PyPI yet; install it from the repository with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install "lib_amazon_api @ git+https://github.com/bitranox/lib_amazon_api"   # the command line
uv add "lib_amazon_api @ git+https://github.com/bitranox/lib_amazon_api"            # in a project
```

Python 3.11 to 3.15, on Linux and Windows.

## Quick Start

You need the three credentials of an SP-API application: its LWA client id and client secret, and
the refresh token a selling partner authorization gives you. Put them, the region, your
marketplaces and your seller id in a `.env` file in the directory you start from:

```bash
AMAZON__CLIENT_ID=amzn1.application-oa2-client.example
AMAZON__CLIENT_SECRET=example-client-secret
AMAZON__REFRESH_TOKEN=Atzr|example-refresh-token
AMAZON__REGION=EU
AMAZON__MARKETPLACE_IDS=DE, FR
AMAZON__SELLER_ID=A2EXAMPLESELLER
```

As environment variables the same names take the prefix `LIB_AMAZON_API___`
(`LIB_AMAZON_API___AMAZON__REGION=EU`).

Check that they work:

```bash
lib-amazon-api health
```

Then ask the Sellers API from Python where you can sell:

```python
from lib_amazon_api.apis.sellers_v1 import SellersClient
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import load_settings

settings = load_settings()
with create_transport(settings) as transport:
    answer = SellersClient(transport).get_marketplace_participations()

for entry in answer.payload or []:
    if entry.marketplace and entry.participation:
        print(entry.marketplace.country_code, entry.participation.is_participating)
```

## Configuration

The settings live in the `[amazon]` section and are read with
[lib_layered_config](https://github.com/bitranox/lib_layered_config): the bundled defaults, then the
app, host and user configuration files, then a `.env` file (searched from the working directory
upward), then the environment. A `.env` line is named `AMAZON__<KEY>`, an environment variable
`LIB_AMAZON_API___AMAZON__<KEY>`; a nested key adds its table, as in `AMAZON__HTTP__MAX_RETRIES`.
As a configuration file:

```toml
[amazon]
client_id = "amzn1.application-oa2-client.example"
client_secret = "example-client-secret"
refresh_token = "Atzr|example-refresh-token"
region = "EU"                        # NA, EU or FE
marketplace_ids = ["DE", "FR"]       # store codes or marketplace ids, all of the region above
seller_id = "A2EXAMPLESELLER"        # needed by asin-for-sku and catalog-search --type SKU
sandbox = false                      # true: calls go to the sandbox hosts; a Restricted Data Token still comes from production
application = "my-tool/1.0"          # added to the user-agent

[amazon.token_cache]
enabled = true                       # share access tokens between processes through a file
refresh_margin = 60.0                # seconds before expiry a token is replaced

[amazon.http]
request_timeout = 30.0               # hard deadline of one SP-API exchange, seconds
lwa_timeout = 15.0                   # hard deadline of one Login with Amazon exchange
max_retries = 4                      # after a 429; after a 5xx or a failed connection for GET, HEAD, OPTIONS, PUT, DELETE (and for any failed token request)
backoff_base = 1.0
backoff_cap = 30.0
call_timeout = 600.0                 # one call in all: limiter waits, token requests, exchanges, retries, backoff

[amazon.restricted_data]
enabled = true
data_elements = ["buyerInfo", "shippingAddress"]
report_documents = false             # true: getReportDocument with a Restricted Data Token too
```

An invalid value stops `load_settings()` with a `ConfigurationError` that names the key and the
reason, never the value. The SP-API and Login with Amazon hosts are not configuration keys: a `.env`
file found above the working directory could otherwise send the credentials elsewhere.

## Calling an API

Each model file is one package under `lib_amazon_api.apis`, named after the API and its version
(`catalog_items_2022_04_01`, `orders_v0`). Its client is named after the API (`SellersClient`); when
more than one version of an API is generated, every one of its clients names its version
(`CatalogItems20220401Client`, `OrdersV0Client`). Parameters are keyword arguments in snake case,
enumerations are the generated enum classes (each a `StrEnum`, so `str()` and an f-string give the
value Amazon uses), and the answer is a pydantic model:

```python
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.apis.catalog_items_2022_04_01.models import SearchCatalogItemsIdentifiersType
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.domain.errors import ApiError

settings = load_settings()
with create_transport(settings) as transport:
    catalog = CatalogItems20220401Client(transport)
    for page in catalog.iter_search_catalog_items_pages(
        identifiers=["4006381333931"],
        identifiers_type=SearchCatalogItemsIdentifiersType.EAN,
        marketplace_ids=["A1PA6795UKMFR9"],
    ):
        for item in page.items or []:
            print(item.asin)
    try:
        catalog.get_catalog_item(asin="B000UNKNOWN", marketplace_ids=["A1PA6795UKMFR9"])
    except ApiError as exc:
        print(exc.status, [error.code for error in exc.errors])
```

Answers are read leniently: a field Amazon's model marks as required but an answer leaves out comes
back as `None`, so check before you use it; a field the model does not declare is kept in
`model_extra`, and an enum value added after the model was generated stays a plain `str`. A
date-time field reads ISO 8601 and also the `Mon Oct 28 18:49:32 UTC 2019` form some of Amazon's
answers use (as an aware UTC `datetime`); any other text that names no time, such as the impossible
`2024-02-30`, still fails the answer; requests send ISO 8601 only. Requests are strict: an unknown
or missing parameter is a `TypeError` before anything is sent. A request body
is held to three rules: every field Amazon's model requires is given, no field the model does not
declare is added (unless the model allows undeclared fields), and an enum field holds only values of
its enum. A model only requests carry checks them when you build it (pydantic's `ValidationError`).
A model answers carry too, such as an `Address`, accepts any of them when built, as an answer needs;
the call then refuses the body with a `TypeError` naming `<Model>.<field>` before anything is sent.

Input that cannot be sent is refused before anything is sent, and none of these is an
`AmazonApiError`:

- `TypeError`: an unknown or missing parameter, or a request body that breaks one of the three rules
  above in a model answers carry too.
- `ValueError`: pydantic's `ValidationError` when you build a request-only model from values that
  break those rules, and `ParameterValueError` (in `lib_amazon_api.domain.errors`) for a path value
  that is empty, `.` or `..` (it would name another resource), a datetime without a timezone, or a
  value outside a limit the model declares (`RequestLimitError`, see
  [Request validation](#request-validation)).

Once the request is built, every failure is an `AmazonApiError` (in `lib_amazon_api.domain.errors`):
`AuthenticationError` when Login with Amazon refuses the credentials, when the SP-API refuses a call
twice (the second time with a freshly fetched token: the credentials, or the application's role
for the operation, such as one with personal data), when the Tokens API refuses a Restricted Data
Token (the message names the setting that sends such calls without one), or when a token answer
gives a lifetime that is not above zero or longer than one day; `ApiError` with Amazon's `errors`
list for any other refusal, `ThrottledError` when the retries after a 429 ran out (of the SP-API or
of Login with Amazon), `RequestTimeoutError` and
`NetworkError` for the connection, and `CallTimeoutError` (a `RequestTimeoutError`) when the next
rate-limiter wait, backoff or exchange would overrun `[amazon.http] call_timeout`; the failure it
would have retried is its `__cause__`. Each generated method's docstring lists what it raises.
Operations that take no selling partner authorization (notifications destinations, for example) take
a grantless scope: `create_transport(settings, scope=GrantlessScope.NOTIFICATIONS)`.

## Request validation

Amazon's models declare limits on what a request may carry, and the client checks them before it
sends anything, so a value outside them fails at once, naming the field, instead of in a round trip:

| Keyword                                | Applies to | Checked as                                                 |
|----------------------------------------|------------|------------------------------------------------------------|
| `minItems`, `maxItems`                 | lists      | the number of items (a comma-separated query list: values) |
| `minLength`, `maxLength`               | strings    | the number of code points (`len()`)                        |
| `minimum`, `maximum`                   | numbers    | inclusive bounds                                           |
| `exclusiveMinimum`, `exclusiveMaximum` | numbers    | make the bound beside them exclusive                       |
| `pattern`                              | strings    | a regex search, see below                                  |

The checks cover path, query and header parameters and every field of a request body at any depth:
fields of models only requests carry, and fields of models answers carry too (an `Address` inside an
order request) when they are sent. Limits on a list's items are checked on each item. A limit on an
alias definition (`MarketplaceId`, `Sku`) applies wherever a field refers to it. A breach raises
`RequestLimitError`, a `ParameterValueError` from `lib_amazon_api.domain.errors`, and nothing is
sent:

```python
from lib_amazon_api.apis.catalog_items_2022_04_01 import CatalogItems20220401Client
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.domain.errors import RequestLimitError

settings = load_settings()
with create_transport(settings) as transport:
    catalog = CatalogItems20220401Client(transport)
    try:  # the model allows one marketplace per search
        catalog.search_catalog_items(marketplace_ids=["A1PA6795UKMFR9", "A13V1IB3VIYZZH"])
    except RequestLimitError as exc:
        print(exc)  # searchCatalogItems: 'marketplaceIds' must hold at most 1 item (maxItems 1 in the model)
        print(exc.operation, exc.field, exc.limit)  # searchCatalogItems 'marketplaceIds' maxItems 1
```

The message names the operation, the parameter (by its wire name) or `<Model>.<field>`, and the
limit; it never repeats the value, which may be personal data. A body that also breaks one of the
three body rules (a required field missing, an undeclared field, an unknown enum value) is refused
for that rule with its `TypeError`, as before.

Patterns run in pydantic-core's regex engine (Rust regex), the one pydantic uses: a pattern is
searched for anywhere in the value unless it anchors itself with `^` and `$`, as JSON Schema
defines it; `$` matches only at the very end (a trailing newline does not slip through); `\d`,
`\w` and `\s` match Unicode digits, word characters and spaces; `\p{L}` and other Unicode classes
work; look-around and back-references do not exist in this engine, and the generator refuses a
request pattern that needs them (none of Amazon's does).

Two keywords are named in the docstrings but not checked: `uniqueItems` and `multipleOf`. A
keyword written on a kind of value it does not apply to (a `maxLength` on a list) is left out.

Answers are not held to these limits: an answer with a longer string or a larger number than the
model allows still decodes, as answers do with unknown fields and enum values.

## Restricted Data Tokens

Operations that return personal data (Orders v0 `getOrder`, `getOrderAddress`, the direct
fulfillment shipping labels and the others Amazon lists) need a Restricted Data Token instead of the
access token. The transport asks the Tokens API for one per operation path, sends the call with it,
and keeps it until shortly before it expires. With `sandbox = true` the token is requested from the
production host of the region (Amazon's sandbox needs a production token), and the call itself goes
to the sandbox. For Orders v0 `getOrders`, `getOrder` and
`getOrderItems` it asks for the data elements in `[amazon.restricted_data] data_elements`; an
application without the matching roles sets `enabled = false` (or empties `data_elements`), and
Amazon then leaves the personal data out or refuses the call. `getReportDocument` goes with the access
token by default: only a report that holds personal data (order reports with buyer data) needs a
Restricted Data Token, and the operation alone does not tell which report that is. To download such
reports set `report_documents = true`; every `getReportDocument` call then goes with a token
requested for its path (no data elements), which the application's role must allow.

## Feed and report documents

The content of a feed or a report travels through a presigned URL, outside the SP-API.
`lib_amazon_api.documents` moves it in 64 KiB pieces, so memory stays flat whatever the size:

```python
from pathlib import Path

from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.feeds_2021_06_30.models import CreateFeedSpecification
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import create_document_transfer, create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.documents import FeedDocuments, ReportDocuments

settings = load_settings()
with create_transport(settings) as transport, create_document_transfer(settings) as transfer:
    feeds = FeedsClient(transport)
    document_id = FeedDocuments(feeds=feeds, transfer=transfer).upload(Path("listings.json"), content_type="application/json; charset=UTF-8")
    feed = feeds.create_feed(
        body=CreateFeedSpecification(feed_type="JSON_LISTINGS_FEED", marketplace_ids=["A1PA6795UKMFR9"], input_feed_document_id=document_id)
    )
    print(feed.feed_id)

    reports = ReportDocuments(reports=ReportsClient(transport), transfer=transfer)
    written = reports.save("amzn1.spdoc.1.4.eu.EXAMPLE", Path("report.tsv"))
    print(written, "bytes")
```

`upload` takes a file, bytes or an iterable of bytes. `save` writes to a temporary file beside the
target and replaces the target only when the document is complete; `chunks` hands the content over
piece by piece instead. On POSIX the saved file is mode 0600, readable by its owner only (a report
can carry personal data), also when it replaces a file that had another mode; on Windows it takes
the access list of its folder. GZIP content is decompressed; any other compression, damaged content or a
refusal by the storage service raises `DocumentError`.

## Command line

The commands read the same configuration. Each takes `--json`, which prints one envelope
`{"ok", "command", "data", "skipped"}` on stdout, with an `error` object when `ok` is false, a usage
error included; `skipped` is always empty, as these commands skip no check. Errors and warnings go
to stderr; text from Amazon's answers is printed with its control characters replaced. The exit code
is 0 when the answer is yes, 1 when the call worked and the answer is no, and 2 on an error.

```bash
lib-amazon-api health                                    # marketplaces and participation
lib-amazon-api call orders_v0 getOrder --param order_id=123-1234567-1234567
lib-amazon-api call catalog_items_2022_04_01 get_catalog_item -p asin=B000TEST01 -p marketplace_ids=A1PA6795UKMFR9
lib-amazon-api asin-for-sku SKU-1 --json                 # needs [amazon] seller_id
lib-amazon-api catalog-search --identifier 4006381333931 --type EAN -m DE
```

`call` takes the API as its package name and the operation as Amazon's id (`getOrder`) or the method
name (`get_order`); a `--param` value is read as JSON when it parses as the parameter's type, else as
text, else as a comma-separated list. `asin-for-sku` lists only the marketplaces that have the
listing; `catalog-search` reads every page of each marketplace's answer. A `-m` store must belong to
the configured region. `lib-amazon-api <command> --help` lists every option.

## Integration tests

`tests/integration/` calls Amazon's hosted SP-API sandbox with the credentials of a sandbox
application (registered in the Solution Provider Portal as "Application type: Sandbox"). The tests
carry the markers `integration` and `local_only`, so `make test` and CI never run them. They call
no production host: Restricted Data Tokens are switched off (the library requests them from
production), and the production endpoint points at an unreachable local port.

Keep the credentials in a file outside the repository, one `key=value` pair per line (`#` starts a
comment line; `security_key` and `token` are accepted as the names of the secret and the refresh
token):

```text
client_id=amzn1.application-oa2-client.example
client_secret=amzn1.oa2-cs.v1.example
refresh_token=Atzr|example-sandbox-refresh-token
```

The client id and secret come from "View sandbox credentials", the refresh token from "Create
Token" on the portal's Sandbox Testing page. Name the file in the environment and run the tests:

```bash
export LIB_AMAZON_API_TEST_CREDENTIALS_FILE=/path/outside/the/repository/amazon-sandbox.txt
make testintegration
```

`LIB_AMAZON_API___AMAZON__CLIENT_ID`, `..._CLIENT_SECRET` and `..._REFRESH_TOKEN` in the environment
work instead of the file; with neither, every integration test skips. The tests send every static
sandbox entry of every model (`x-amzn-api-sandbox`) through the generated client and compare the
answer with the model's canned response; an entry the sandbox answers differently is a strict
`xfail` listed with its reason in `tests/integration/sandbox_known.py`. They also run the FBA
Inventory dynamic sandbox end to end, `health` and `catalog-search` through the command line, and a
report download.

## Architecture

The package is layered, and `make test` enforces it with an import-linter `layers` contract
(`[tool.importlinter]` in `pyproject.toml`): a module imports only from the layers below its own,
and the modules sharing a layer do not import each other.

| Layer (top to bottom)        | Responsibility                                                                   |
|------------------------------|----------------------------------------------------------------------------------|
| `cli`                        | The rich-click commands, the `--json` envelope, exit codes                       |
| `composition`, `commands`    | Builds the transport from the settings; the work behind each command             |
| `documents`                  | Feed and report documents, streamed                                              |
| `adapters`, `apis`, `config` | HTTP, Login with Amazon, rate limiter, token cache; generated clients; settings  |
| `application`                | The ports the generated clients and the transport meet at; the operation request |
| `domain`                     | Errors, marketplaces, credentials, rate limits, restricted operations            |

The generated packages under `apis` are written by `scripts/generate_apis.py` from the models
vendored in `spec/`.
[Module reference](docs/systemdesign/module_reference.md) describes each module.

## Further Documentation

- [Module reference](docs/systemdesign/module_reference.md) - the modules, the call path, testing
- [SP-API facts](docs/systemdesign/sp-api-facts.md) - the verified facts about Amazon's API the design rests on
- [Design plan](docs/plans/2026-12-10-lib-amazon-api-design.md) - the design and its milestones
- [Development](docs/development.md) - the developer workflow and make targets
- [Contributor Guide](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)
- [AI Transparency](ai-transparency.md) and [Our Stance on AI](ai-stance.md)

## License

MIT, see [LICENSE](LICENSE). Amazon's Selling Partner API models, which the client is generated
from, are licensed under Apache-2.0 by Amazon.
