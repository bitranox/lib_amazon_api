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

**Status: released on PyPI (0.1.1), in active development.** The
[module reference](docs/systemdesign/module_reference.md) describes the code as it is.

## Contents

- [Installation](#installation)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Calling an API](#calling-an-api)
- [Request validation](#request-validation)
- [Restricted Data Tokens](#restricted-data-tokens)
- [Feed and report documents](#feed-and-report-documents)
- [Reading documents into their models](#reading-documents-into-their-models)
- [Command line](#command-line)
- [Integration tests](#integration-tests)
- [Architecture](#architecture)
- [Further Documentation](#further-documentation)
- [License](#license)

## Installation

Install it from PyPI with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install lib_amazon_api   # the command line
uv add lib_amazon_api            # in a project
```

The other ways (pip, pipx, uvx, a cooldown against hijacked releases) are in
[docs/installation.md](docs/installation.md).

Python 3.11 to 3.15, on Linux and Windows, including the free-threaded builds of 3.14 and 3.15.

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
app, host and user configuration files ([where they go](#where-the-configuration-files-go)), then a `.env` file (searched from the working directory
upward), then the environment. A `.env` line is named `AMAZON__<KEY>`, an environment variable
`LIB_AMAZON_API___AMAZON__<KEY>`; a nested key adds its table, as in `AMAZON__HTTP__MAX_RETRIES`.
As a configuration file:

```toml
[amazon]
client_id = "amzn1.application-oa2-client.example"
client_secret = "example-client-secret"
refresh_token = "Atzr|example-refresh-token"
region = "EU"                        # NA, EU or FE
marketplace_ids = ["DE", "FR"]       # store codes (DE-NONAMAZON for sales outside Amazon) or marketplace ids, all of the region above
seller_id = "A2EXAMPLESELLER"        # needed by asin-for-sku and catalog-search --type SKU; see "Finding your seller id"
sandbox = false                      # true: calls go to the sandbox hosts; a Restricted Data Token still comes from production
application = "my-tool/1.0"          # Name/Version put in front of the user-agent, at most 200 characters

[amazon.token_cache]
enabled = true                       # share access tokens between processes through a file
path = ""                            # the cache file, absolute (~ is expanded); empty: lwa_tokens.json in the per-user cache folder
refresh_margin = 60.0                # seconds before expiry a token is replaced (0 to 3000), Restricted Data Tokens too
lock_timeout = 10.0                  # seconds to wait for the cache file's lock, above 0, at most 3600

[amazon.http]
request_timeout = 30.0               # hard deadline of one SP-API exchange, seconds, above 0, at most 2147483
lwa_timeout = 15.0                   # hard deadline of one Login with Amazon exchange, seconds, above 0, at most 2147483
max_retries = 4                      # 0 to 20, after a 429; after a 5xx or a failed connection for GET, HEAD, OPTIONS, PUT, DELETE (and for any failed token request)
backoff_base = 1.0                   # first backoff step, seconds, above 0, at most 3600; not above backoff_cap (create_transport checks)
backoff_cap = 30.0                   # longest backoff step, seconds, above 0, at most 3600
call_timeout = 600.0                 # one call in all: limiter waits, token requests, exchanges, retries, backoff; seconds, above 0, at most 2147483

[amazon.documents]                   # feed and report document transfers (see "Feed and report documents")
socket_timeout = 30.0                # seconds one socket operation of a transfer may take (not the whole transfer), above 0, at most 2147483
max_retries = 4                      # retries of one download or upload after its first attempt, in all, 0 to 20
backoff_base = 1.0                   # first backoff step, seconds, above 0, at most 3600; not above backoff_cap (create_document_policy checks)
backoff_cap = 30.0                   # longest backoff step, seconds, above 0, at most 3600
max_document_bytes = 33554432        # longest JSON document ReportContent.parse reads whole, bytes (32 MiB), 1 to 1 TiB
max_row_bytes = 1048576              # longest row ReportContent.rows reads, bytes (1 MiB), 1 to 1 TiB

[amazon.restricted_data]
enabled = true                       # restricted operations with a Restricted Data Token; false: with the access token
data_elements = ["buyerInfo", "shippingAddress"]  # any of buyerInfo, shippingAddress, buyerTaxInformation; [] for none
report_documents = false             # true: getReportDocument with a Restricted Data Token too

[amazon.rate_limit]                  # the client-side rate limiter (see below)
enabled = true                       # false: send at once, leave the pace to Amazon's 429 answers and the retries
share = 1.0                          # fraction of every rate and burst this process uses, above 0, at most 1

[amazon.rate_limit.overrides]        # rate (req/s, above 0, at most 1000) and burst (1 to 1000) by <api>.<operationId>
# "orders_v0.getOrders" = { rate = 0.5, burst = 30 }
```

An override's key holds a dot, so a `.env` or environment name cannot spell one entry; there the
whole table is one JSON object, whose entries are added to those of the configuration files:

```bash
export LIB_AMAZON_API___AMAZON__RATE_LIMIT__OVERRIDES='{"orders_v0.getOrders": {"rate": 0.5, "burst": 30}}'
# or, in a .env file:
# AMAZON__RATE_LIMIT__OVERRIDES={"orders_v0.getOrders": {"rate": 0.5, "burst": 30}}
```

Each key's full description, with its `.env` and environment spelling, is in the bundled
`src/lib_amazon_api/defaultconfig.d/20-amazon.toml`. An invalid value stops `load_settings()` with a
`ConfigurationError` that names the key and the reason, never the value. Three rules are checked
where the value is used, with a `ConfigurationError` too: `create_transport` refuses an
`[amazon.http] backoff_base` above its `backoff_cap` and an override key that names no operation,
and `create_document_policy` refuses an `[amazon.documents] backoff_base` above its `backoff_cap`.
The SP-API and Login with Amazon hosts are not configuration keys: a `.env` file found above the
working directory could otherwise send the credentials elsewhere.

In code, `settings_from_section` validates a whole `[amazon]` section given as a mapping and raises
the same `ConfigurationError`. To change a value of the loaded settings, change their dump and
validate it again; `model_copy(update=...)` does not validate, so it would accept any value:

```python
from lib_amazon_api.config import load_settings, settings_from_section

data = load_settings().model_dump()
data["http"]["max_retries"] = 2
data["rate_limit"]["overrides"]["orders_v0.getOrders"] = {"rate": 0.5, "burst": 30}
settings = settings_from_section(data)
print(settings.http.max_retries, settings.rate_limit.overrides["orders_v0.getOrders"])
```

which prints `2 rate=0.5 burst=30`; with `99` in place of `2` it raises `ConfigurationError` with the
message `invalid [amazon] configuration: amazon.http.max_retries: Input should be less than or equal to 20`.
`load_settings(get_config(profile="staging"))` loads a [profile](#where-the-configuration-files-go).

The token cache is shared between processes; the rate limiter is not. Every transport of one process
draws from the same buckets, but each process has its own, so several processes calling for one
seller can together send faster than Amazon's rate, and Amazon then answers 429, which the transport
retries. `[amazon.rate_limit] share` keeps them within it: with N such processes, `1 / N` (0.5 for
two) cuts every rate and burst of each process to its part. `overrides` sets the rate and burst of
one operation per seller for a usage plan above the documented one, in production and against the
sandbox alike. Where Amazon also limits the operation per application, across all its sellers
(Catalog Items, Listings Items, Listings Restrictions, Product Type Definitions), the limiter keeps a
second bucket shared by every seller; an override raises it to its own rate and burst where they are
lower, so one seller can use the whole override, and never lowers it. `share` still applies, and an
answer's `x-amzn-RateLimit-Limit` header no longer moves an overridden operation; a key that names no
operation stops `create_transport` with a `ConfigurationError`. Without an override, the sandbox
paces every operation at 5 requests per second, burst 15, with no application-wide bucket, and an
answer's rate header never sets a rate below 0.0056 requests per second (the lowest Amazon
documents). `enabled = false` sends every call at once and leaves the pace to Amazon's 429 answers
and the retries after them.

### Where the configuration files go

Each layer is one `config.toml` plus every `*.toml` in the `config.d/` directory beside it, read after
it in name order; a later file sets only the keys it names. The app layer is for every user of the
machine, the host layer for one machine (a shared configuration tree for several hosts), the user
layer for one account:

- Linux:
  - app: `/etc/xdg/lib_amazon_api/config.toml`, then `/etc/lib_amazon_api/config.toml`
  - host: `/etc/xdg/lib_amazon_api/hosts/<hostname>.toml` (its fragments in `hosts/<hostname>.d/`)
  - user: `~/.config/lib_amazon_api/config.toml` (`$XDG_CONFIG_HOME/lib_amazon_api/` when set)
- macOS:
  - app: `/Library/Application Support/bitranox/lib_amazon_api/config.toml`
  - host: `/Library/Application Support/bitranox/lib_amazon_api/hosts/<hostname>.toml`
  - user: `~/Library/Application Support/bitranox/lib_amazon_api/config.toml`
- Windows:
  - app: `%ProgramData%\bitranox\lib_amazon_api\config.toml`
  - host: `%ProgramData%\bitranox\lib_amazon_api\hosts\<hostname>.toml`
  - user: `%APPDATA%\bitranox\lib_amazon_api\config.toml`

`<hostname>` is the machine's name as Python's `socket.gethostname()` returns it. A missing file or
directory is skipped. To set a value, write it under its table in one of these files; for the
current user on Linux:

```bash
mkdir -p ~/.config/lib_amazon_api
cat > ~/.config/lib_amazon_api/config.toml <<'TOML'
[amazon]
region = "EU"

[amazon.http]
max_retries = 2

[amazon.rate_limit.overrides]
"orders_v0.getOrders" = { rate = 0.5, burst = 30 }
TOML
python -c "from lib_amazon_api.config import load_settings; s = load_settings(); print(s.region, s.http.max_retries)"
```

which prints `EU 2`. A profile keeps a second set of files: `get_config(profile="staging")`
reads `profile/staging/` below each of these directories (for example
`~/.config/lib_amazon_api/profile/staging/config.toml`) in place of the files above; the bundled
defaults, the `.env` file and the environment still apply, and `load_settings(get_config(profile="staging"))`
validates the result.

### Finding your seller id

`seller_id` is the seller id Amazon also calls the merchant token: 14 characters beginning with
`A`. Listings Items, `asin-for-sku` and `catalog-search --type SKU` need it, and no SP-API operation
returns it to you directly (Sellers `getAccount` has no such field).

Seller Central's account details page (`https://sellercentral-europe.amazon.com/account/details`
for the European stores) is not the place to copy it from: it shows more than one identifier of
that shape, and the one labelled "Kontokennung" (account identifier) on the German page was refused
with HTTP 400 "Invalid 'sellerId' provided".

The id appears on your own offers instead. Every offer lists the `SellerId` of the seller behind
it, so the ASINs of your recent orders lead to it. Listings Items answers only for the seller your
credentials belong to, which picks yours out of the other sellers of the same products:

```python
from datetime import UTC, datetime, timedelta

from lib_amazon_api.apis.listings_items_2021_08_01 import ListingsItems20210801Client
from lib_amazon_api.apis.orders_2026_01_01 import Orders20260101Client
from lib_amazon_api.apis.product_pricing_v0 import ProductPricingV0Client
from lib_amazon_api.apis.product_pricing_v0.models import GetItemOffersItemCondition
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.domain.errors import ApiError

MARKETPLACE = "A1PA6795UKMFR9"  # the store your orders come from, here amazon.de

settings = load_settings()
with create_transport(settings) as transport:
    # 1. The ASINs of your recent orders: you sell each of them.
    orders = Orders20260101Client(transport).search_orders(
        created_after=datetime.now(UTC) - timedelta(days=30), marketplace_ids=[MARKETPLACE], max_results_per_page=5
    )
    asins = {item.product.asin for order in orders.orders or [] for item in order.order_items or [] if item.product and item.product.asin}
    # 2. The sellers offering those ASINs: one of them is you.
    candidates: set[str] = set()
    for asin in sorted(asins)[:3]:
        offers = ProductPricingV0Client(transport).get_item_offers(marketplace_id=MARKETPLACE, asin=asin, item_condition=GetItemOffersItemCondition.NEW)
        candidates |= {offer.seller_id for offer in (offers.payload.offers if offers.payload else None) or [] if offer.seller_id}
    # 3. Listings Items answers only for the seller your credentials belong to.
    for candidate in sorted(candidates):
        try:
            ListingsItems20210801Client(transport).search_listings_items(seller_id=candidate, marketplace_ids=[MARKETPLACE], page_size=1)
        except ApiError:
            continue
        print("your seller id:", candidate)
```

It sends one `searchOrders`, up to three `getItemOffers` (at most one every two seconds) and one
`searchListingsItems` per seller found, and needs an order of the last 30 days in that store. The
seller profile `https://www.amazon.de/sp?seller=<id>` (the TLD of your store) then shows your shop.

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
answers use (as an aware UTC `datetime`). ISO 8601 text with an offset or `Z` gives an aware
`datetime`; a date alone (`2024-01-01`) or a time without an offset gives a naive one, as Amazon
names no zone for it. Any other text that names no time, such as the impossible `2024-02-30`, fails
the answer with `UnexpectedResponseError`; requests send ISO 8601 only. Requests are strict: an unknown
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
  that is empty, `.` or `..` (it would name another resource), a datetime without a timezone or a
  number that is NaN or infinite (in a parameter or anywhere in a body: neither can be sent as it
  is), a header value that is not printable ASCII, a value of a comma-separated query parameter
  that holds a comma (it would split into two values), or a value outside a limit the model
  declares (`RequestLimitError`, see [Request validation](#request-validation)).

Once the request is built, every failure is an `AmazonApiError` (in `lib_amazon_api.domain.errors`):
`AuthenticationError` when Login with Amazon refuses the credentials, when the SP-API refuses a call
twice (the second time with a freshly fetched token), or once with a token that was itself fetched
after an earlier refusal (such a token is kept, and not renewed again: a refusal that a new token
cannot change - a missing role - then costs no token request per call, and a newer token another
process stored in the shared cache is left alone; the message names the possible causes - a role
the application lacks, an API not served on the region's host, or a grantless operation called
with a seller's refresh token - and ends with Amazon's error code and message, for example
`... Amazon's answer: Unauthorized: Access to requested resource is denied.`), when the Tokens API
refuses a Restricted Data Token with 401 or 403 with a fresh access token, or when a token answer
gives a lifetime that is not above zero or longer than one day; `ApiError` with Amazon's `errors`
list for any other refusal, `ThrottledError` when the retries after a 429 ran out (of the SP-API or
of Login with Amazon), `RequestTimeoutError` and
`NetworkError` for the connection, and `CallTimeoutError` (a `RequestTimeoutError`) when the next
rate-limiter wait, backoff or exchange would overrun `[amazon.http] call_timeout`; the failure it
would have retried is its `__cause__`. `UnexpectedResponseError` is a 2xx answer that does not fit
the operation's model even when read leniently (its `problems` name each field and reason, never
the value), and `SandboxOnlyOperationError` a sandbox-only operation (a test-data helper such as
`createSandboxShipment`) called through a transport for production, refused before anything is
sent. Each generated method's docstring lists what it raises.

Operations that take no selling partner authorization (notifications destinations, for example) take
a grantless scope: `create_transport(settings, scope=GrantlessScope.NOTIFICATIONS)`, with
`GrantlessScope` from `lib_amazon_api.domain`. Its other scopes are `CLIENT_CREDENTIAL_ROTATION`
(Application Management `rotateApplicationClientSecret`) and `SHIPMENTS_TRACK` (Tracking
`getShipmentTracking`).

An operation Amazon's model marks deprecated still works and emits a `DeprecationWarning` that
points at the line that called it. Orders v0 `getOrders`, `getOrder`, `getOrderItems`,
`getOrderAddress`, `getOrderBuyerInfo` and `getOrderItemsBuyerInfo`, which this README uses as
examples, are deprecated that way; Orders 2026-01-01 (`orders_2026_01_01`) covers them with `searchOrders` and `getOrder`,
which answer an order with its items and, through `included_data` (`BUYER`, `RECIPIENT`), its buyer
and recipient.

## Request validation

Amazon's models declare limits on what a request may carry, and the client checks them before it
sends anything, so a value outside them fails at once, naming the field, instead of in a round trip:

| Keyword                                | Applies to | Checked as                                                 |
|----------------------------------------|------------|------------------------------------------------------------|
| `minItems`, `maxItems`                 | lists      | the number of items (a comma-separated query list: values) |
| `uniqueItems`                          | lists      | no item twice, compared as JSON compares them (see below)  |
| `minLength`, `maxLength`               | strings    | the number of code points (`len()`)                        |
| `minimum`, `maximum`                   | numbers    | inclusive bounds                                           |
| `exclusiveMinimum`, `exclusiveMaximum` | numbers    | make the bound beside them exclusive                       |
| `multipleOf`                           | numbers    | a whole multiple of the step, in decimal (`0` counts)      |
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
for that rule with its `TypeError` (see [Calling an API](#calling-an-api)).

Patterns run in pydantic-core's regex engine (Rust regex), the one pydantic uses: a pattern is
searched for anywhere in the value unless it anchors itself with `^` and `$`, as JSON Schema
defines it; `$` matches only at the very end (a trailing newline does not slip through); `\d`,
`\w` and `\s` match Unicode digits, word characters and spaces; `\p{L}` and other Unicode classes
work; look-around and back-references do not exist in this engine, and the generator refuses a
request pattern that needs them (none of Amazon's does).

`uniqueItems` refuses a list in which an item equals an earlier one; the message names the later
item's index and the earlier one's (`GetSellingPartnerMetricsRequest.metrics[2] must differ from
item [0] (uniqueItems true in the model)`). Items compare as JSON values do: `1` equals `1.0`,
`True` does not equal `1`, an enum member equals its value, and a model, dict or list compares by
its JSON form as the request body sends it (by alias, unset fields left out, object keys in any
order). An empty list and a list of one item pass. Whether Amazon itself refuses a repeated item is
unverified; the check follows the model. `multipleOf` compares the number as written in decimal, so
`0.3` is a multiple of `0.1`; infinity and NaN are multiples of nothing. `minLength` and
`maxLength` written on a list count its items: Amazon's messaging model limits the attachments of
five requests that way, so `sendInvoice`, `confirmCustomizationDetails`, `createLegalDisclosure`,
`CreateWarranty` and `createDigitalAccessKey` refuse a sixth attachment, and `sendInvoice` and
`CreateWarranty` an empty list (`None`, no list at all, passes: the list is optional); the message names the
keyword the model writes (`InvoiceRequest.attachments must hold at most 5 items (maxLength 5 in
the model)`). Whether Amazon itself refuses a sixth attachment is unverified. Any other keyword
written on a kind of value it does not apply to (`pattern` on a number) is left out.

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
requested for its concrete document path (Amazon allows only a specific path for this operation;
no data elements), which the application's role must allow. That token is asked for on each call and not
kept.

When the Tokens API answers such a request with 400 `InvalidInput` "Invalid or unsupported document
ID found" (it does for the document of a report that holds no personal data, such as a settlement
report), the call is sent with the access token instead and the logger
`lib_amazon_api.adapters.restricted_tokens` writes a WARNING naming the operation and the document
path. What Amazon answers for a restricted report when the application lacks the role is not known,
so a report that does hold personal data may come back without it; the WARNING says so. The answer
is not remembered: every call asks again. The match ignores case, runs of whitespace and a trailing
period; any other code, a longer message, or another status still raises as below.

When the Tokens API refuses a token, nothing is sent for the call, and the error names the
operation you called, what its token was asked for, the possible causes, the settings above that
send the call without a token, and ends with Amazon's first error code and message:

- `ApiError` (status 400) for an answer like `InvalidInput: Application does not have access to
  one or more requested data elements: [buyerInfo, shippingAddress]` (the application lacks the role
  for a data element in `data_elements`);
- `AuthenticationError` (status 401 or 403) when the request is refused with a fresh access token;
  the application may hold none of the roles the Tokens API requires.

`status`, `errors` and `operation` (`createRestrictedDataToken`) are the Tokens API's own.

## Feed and report documents

The content of a feed or a report travels through a presigned URL, outside the SP-API.
`lib_amazon_api.documents` moves it in 64 KiB pieces, so memory stays flat whatever the size:

```python
from pathlib import Path

from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.feeds_2021_06_30.models import CreateFeedSpecification
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.documents import FeedDocuments, ReportDocuments

settings = load_settings()
policy = create_document_policy(settings)  # [amazon.documents]: retries and parse limits
with create_transport(settings) as transport, create_document_transfer(settings) as transfer:
    feeds = FeedsClient(transport)
    document_id = FeedDocuments(feeds=feeds, transfer=transfer, policy=policy).upload(Path("listings.json"), content_type="application/json; charset=UTF-8")
    feed = feeds.create_feed(
        body=CreateFeedSpecification(feed_type="JSON_LISTINGS_FEED", marketplace_ids=["A1PA6795UKMFR9"], input_feed_document_id=document_id)
    )
    print(feed.feed_id)

    reports = ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=policy)
    written = reports.save("amzn1.spdoc.1.4.eu.EXAMPLE", Path("report.tsv"))
    print(written, "bytes")

    with reports.download("amzn1.spdoc.1.4.eu.EXAMPLE") as content:
        print(content.charset)  # for example "UTF-8"; None when the storage service names none
        content.save(Path("report.tsv"))
```

`upload` takes a file, bytes or an iterable of bytes. `save` writes to a temporary file beside the
target and replaces the target only when the document is complete; `chunks` hands the content over
piece by piece instead. On POSIX the saved file is mode 0600, readable by its owner only (a report
can carry personal data), also when it replaces a file that had another mode; on Windows it takes
the access list of its folder. GZIP content is decompressed; any other compression, damaged content or a
refusal by the storage service raises `DocumentError`.

The content stays bytes; the library never decodes it to text. `download` starts the transfer and
returns a `ReportContent` once the storage service has answered, so its `content_type` (the header
as sent, or `None`) and `charset` (that header's `charset` parameter, unquoted and as written, or
`None` when there is none) can be read before the content; then iterate it or `save` it, inside a
`with` block that releases the connection. Measured: production settlement reports (flat file and
XML) answer `text/plain; charset=UTF-8`; the sandbox's report documents name no charset; other
report types are unverified.

A transfer that fails with HTTP 500, 502, 503 or 504 from the storage service, a dropped connection
or a socket timeout is retried, as `[amazon.documents]` says: up to `max_retries` retries for the
whole download or upload, each after a backoff (half of `min(backoff_cap, backoff_base * 2**(n-1))`
plus a random share of the other half). `[amazon.documents] socket_timeout` bounds each socket
operation of a transfer. Another 4xx, damaged content and an unknown compression are raised at
once.

- A download (`save`, `chunks`, iterating a `ReportContent`, `save_result`, `result_chunks`)
  continues from the next byte it has not received, asking with `Range: bytes=<n>-`. A 206 answer
  whose `Content-Range` starts there is read on; a 200 answer (a storage service that ignores the
  range) is read from the start with the first `n` bytes dropped; a 206 that starts elsewhere
  raises `DocumentError`. GZIP decompression goes on across the break with the same state, and a
  caller iterating the content sees no break. Measured: sandbox report URLs and production
  settlement report URLs answer a Range with 206; other report types and feed results are
  unverified, which is what the fallback is for.
- A presigned URL expires after 5 minutes (Amazon's Feeds and Reports models). A download uses
  its URL again while it is younger than 4 minutes (`URL_REUSE_SECONDS`) and otherwise asks
  `getReportDocument` or `getFeedDocument` for a fresh one. A 403 from the storage service gets one
  fresh URL at once (it counts as a retry); a second 403 is raised.
- An upload is sent again whole, to the same URL, only while that URL is younger than 4 minutes;
  it never creates a second feed document. When no retry is left, the URL is too old, or the
  content cannot be read again, `upload` raises `DocumentError` naming the feed document, for
  example `the upload of feed document amzn1.tortuga.4.eu.EXAMPLE failed (...); its URL would be
  older than 240 seconds, and a new URL would mean a new feed document: call upload() again, which
  creates a new feed document`. A file, bytes and an iterable given without `size` (spooled to a
  temporary file before `createFeedDocument`) are sent again; an iterable given with `size` is read
  once and its upload is not retried. A 403 on an upload is raised at once.
- A `DocumentTransfer` of your own receives `start=` only when a download continues; one written
  without that keyword still downloads, but a resume then fails with its `TypeError`. The retries
  and parse limits are not the transfer's: `FeedDocuments` and `ReportDocuments` take them as
  `policy=`, which `create_document_policy(settings)` builds from `[amazon.documents]`, so a
  transfer of your own, or a wrapper around the library's, keeps the configured values.

## Reading documents into their models

`lib_amazon_api.schemas` holds a Pydantic model for every JSON report, notification and feed
schema in Amazon's spec, one module per schema file, generated like the API clients. Report and
notification models only parse: unknown fields are kept, enum values stay open and every field
is optional. The feed models are what you build: unknown fields are refused and required fields
must be given. No model is re-exported from the package (two versions of one document share a
class name); import it from its module, or look it up with the functions below. The Data Kiosk
schemas in the spec are GraphQL files (`spec/schemas/data-kiosk/*.graphql`), not JSON Schema, and
have no models here.

### JSON reports

`ReportContent.rows(model)` hands a downloaded JSON report out row by row: each element of a root
array as its row model, named by the root model's attribute, and each other root member (the
report specification) once, in document order. One row and one 64 KiB piece are held at a time.
`ReportContent.parse(model)` reads the whole report into its root model instead.

```python
from lib_amazon_api.apis.reports_2021_06_30 import ReportsClient
from lib_amazon_api.composition import create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.documents import ReportDocuments
from lib_amazon_api.schemas import report_model
from lib_amazon_api.schemas.reports.seller_sales_and_traffic_report import SalesAndTrafficByAsin, SellerSalesAndTrafficReport

print(report_model("GET_SALES_AND_TRAFFIC_REPORT").__name__)

settings = load_settings()
policy = create_document_policy(settings)  # [amazon.documents]: retries and parse limits
with create_transport(settings) as transport, create_document_transfer(settings) as transfer:
    reports = ReportDocuments(reports=ReportsClient(transport), transfer=transfer, policy=policy)
    with reports.download("amzn1.spdoc.1.4.eu.SALES") as content:
        for name, row in content.rows(SellerSalesAndTrafficReport):
            if isinstance(row, SalesAndTrafficByAsin) and row.sales_by_asin is not None:
                print(name, row.child_asin, row.sales_by_asin.units_ordered)

    with reports.download("amzn1.spdoc.1.4.eu.SALES") as content:
        report = content.parse(SellerSalesAndTrafficReport)
        print(len(report.sales_and_traffic_by_asin or []), "rows")
```

`report_model(report_type, audience=None)` finds the root model of a report type; the coupon
performance report has one schema per audience, so it needs `audience="seller"` or `"vendor"`.
Two limits in `[amazon.documents]` guard against a broken or hostile document: `parse` refuses a
document longer than `max_document_bytes` (32 MiB) before reading the rest, since the whole parse
holds several times that much, and `rows` refuses a row (or other root member) longer than
`max_row_bytes` (1 MiB, about 200 times the largest row in Amazon's examples). The content is
read in the charset the storage service names: UTF-8 (or none, or ASCII) as it is, a single-byte
charset that keeps ASCII (`ISO-8859-1`, `windows-1252`) decoded row by row; a multi-byte charset
such as `Shift_JIS` or `UTF-16` raises `DocumentError`. So does content that is not a JSON object
of rows, is cut short, or has a row that does not fit its model; the message names the row and
the field, never the value.

A feed's processing report reads the same way, through the functions the two methods call:
`parse_document(chunks, ListingsFeedProcessingReport, limits=policy.limits)` or `iter_rows(...)`
over `FeedDocuments.result_chunks(feed_document_id)`.

### Notifications

`parse_notification(body)` reads an SQS message body, in either of the two envelope spellings
Amazon uses (`NotificationType` or `notificationType`), into the model of its notification type and
payload version. A type or version with no model is not refused: it comes back with the typed
envelope and its payload as plain JSON values, and `has_model` is false. `FEED_PROCESSING_FINISHED`
and `REPORT_PROCESSING_FINISHED` read into their model at payload version `2020-09-04` (what their
schema files name) and at `1.0` (what Amazon's documentation page names).

```python
from lib_amazon_api.schemas import parse_notification

body = """{"NotificationVersion": "1.0", "NotificationType": "ORDER_CHANGE", "PayloadVersion": "1.0",
"EventTime": "2026-01-02T03:04:05Z", "Payload": {"OrderChangeNotification": {"AmazonOrderId": "123-1234567-1234567"}}}"""

notification = parse_notification(body)
print(notification.envelope.notification_type, notification.has_model, type(notification.document).__name__)
print(notification.envelope.event_time)

unknown = parse_notification('{"notificationType": "A_TYPE_ADDED_LATER", "payload": {"x": 1}}')
print(unknown.has_model, unknown.envelope.payload)
```

A body that is not a JSON object with a notification type raises `DocumentError`, and so does a
known notification that does not fit its model. An EventBridge event is refused with a hint to
pass the notification it carries: Amazon's documentation shows no example of that event, so the
library does not guess where the notification sits in it.

### Listings feeds

`FeedDocuments.upload_listings_feed(header, messages)` checks every message against the feed's
models and their limits, writes the `JSON_LISTINGS_FEED` message by message and uploads it with the
content type `application/json; charset=UTF-8`. A message that breaks its model or a limit raises
before anything is sent; a generator of messages keeps the feed out of memory.
`listings_feed_json(header, messages)` is the writer alone, for a caller that sends the bytes itself.

```python
from lib_amazon_api.apis.feeds_2021_06_30 import FeedsClient
from lib_amazon_api.apis.feeds_2021_06_30.models import CreateFeedSpecification
from lib_amazon_api.composition import create_document_policy, create_document_transfer, create_transport
from lib_amazon_api.config import load_settings
from lib_amazon_api.documents import FeedDocuments
from lib_amazon_api.domain import RequestLimitError
from lib_amazon_api.schemas.feeds.listings_feed_schema_v2 import Header, MessagesDelete


def deletions(skus: list[str]):
    for number, sku in enumerate(skus, start=1):
        yield MessagesDelete(message_id=number, sku=sku)


settings = load_settings()
policy = create_document_policy(settings)  # [amazon.documents]: retries and parse limits
with create_transport(settings) as transport, create_document_transfer(settings) as transfer:
    feeds = FeedsClient(transport)
    documents = FeedDocuments(feeds=feeds, transfer=transfer, policy=policy)
    document_id = documents.upload_listings_feed(Header(seller_id="A2EXAMPLESELLER"), deletions(["SKU-1", "SKU-2"]))
    feed = feeds.create_feed(
        body=CreateFeedSpecification(feed_type="JSON_LISTINGS_FEED", marketplace_ids=["A1PA6795UKMFR9"], input_feed_document_id=document_id)
    )
    print(document_id, feed.feed_id)

    try:
        documents.upload_listings_feed(Header(seller_id="A2EXAMPLESELLER"), deletions(["SKU-3", ""]))
    except RequestLimitError as refused:
        print(refused)
```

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
lib-amazon-api info                                      # the installed package's metadata
```

`call` takes the API as its package name and the operation as Amazon's id (`getOrder`) or the method
name (`get_order`); a `--param` value is read as JSON when it parses as the parameter's type, else as
text, else as a comma-separated list. `asin-for-sku` lists only the marketplaces that have the
listing; `catalog-search` reads every page of each marketplace's answer. A `-m` store must belong to
the configured region. `lib-amazon-api <command> --help` lists every option.

`--version` prints the version. `--traceback` (the default) shows the full Python traceback of an
unexpected error and `--no-traceback` only its message; a failed SP-API call or a configuration
error prints one `error:` line either way. A deprecated operation called through `call` prints its
`DeprecationWarning` as a `warning:` line on stderr.

## Integration tests

`tests/integration/` calls Amazon's hosted SP-API sandbox with the credentials of a sandbox
application (registered in the Solution Provider Portal as "Application type: Sandbox"). The tests
carry the markers `integration` and `local_only`, so `make test` and CI never run them. The sandbox
tests call no production host: Restricted Data Tokens are switched off (the library requests them
from production), and the production endpoint points at an unreachable local port. The read-only
production tests (below) run only when their own variables are set.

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
work instead of the file; with neither, every sandbox test skips. The tests send every static
sandbox entry of every model (`x-amzn-api-sandbox`) through the generated client and compare the
answer with the model's canned response; an entry the sandbox answers differently is a strict
`xfail` listed with its reason in `tests/integration/sandbox_known.py`. An entry goes to the one
sandbox host that serves its operation where the sandbox serves it on one host only (measured,
`SANDBOX_HOSTS` in `tests/integration/sandbox_cases.py`), else to the region of the marketplace it
names, else to the NA host. A grantless operation is sent with a token for its scope, and Login
with Amazon grants that token to a production application only (a sandbox application's request
answers 400 `invalid_scope`), so the 18 grantless entries use the production credentials file of
the next section and skip without it; they still go to the sandbox hosts only. They also
run the FBA Inventory dynamic sandbox end to end, `health` and `catalog-search` through the command
line, and a report download.

### Read-only tests against a live seller account

`tests/integration/test_live_production_readonly.py` calls the production host with an application
a seller authorized. It runs only when both variables are set; the library's own
`LIB_AMAZON_API___AMAZON__*` variables never turn it on:

```bash
export LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE=/path/outside/the/repository/amazon-production.txt
export LIB_AMAZON_API_TEST_PRODUCTION_REGION=EU   # NA, EU or FE: the seller's region
make testintegration
```

The file has the format above (`auth_token` is accepted as the refresh token's name too). Every
client call goes through a guard that refuses any operation that is not a GET before it leaves the
process. The one exception is a Listings Items submission in Amazon's validation-only mode
(`mode=VALIDATION_PREVIEW`), which Amazon checks and does not save, so a run changes nothing on the
account. Those tests submit a stock of 0 for one of the seller's own listings and a new offer with
a stock of 0, then read back that nothing changed and nothing was created. They need the seller id
([Finding your seller id](#finding-your-seller-id)) and skip without it. Give it as a `seller_id=`
line in the credentials file, or in the environment (which wins):

```bash
export LIB_AMAZON_API_TEST_PRODUCTION_SELLER_ID=A1EXAMPLESELLER
```

Because the account's data changes, the tests
assert the names of the fields an answer carries and how the library behaves, never a value, and a
test whose data the account lacks at the moment (no order in the last 30 days, no finished
settlement report) skips. Without the seller id a full run sends ten SP-API calls, three Tokens API
requests, three Login with Amazon requests and two downloads; the Listings Items tests add one
search per Amazon store until one holds a listing the seller fulfils, two validation previews and
two reads. The library's rate limiter spaces them.

## Architecture

The package is layered, and `make test` enforces it with an import-linter `layers` contract
(`[tool.importlinter]` in `pyproject.toml`): a module imports only from the layers below its own,
and the modules sharing a layer do not import each other.

| Layer (top to bottom)        | Responsibility                                                                    |
|------------------------------|-----------------------------------------------------------------------------------|
| `cli`                        | The rich-click commands, the `--json` envelope, exit codes                        |
| `composition`, `commands`    | Builds the transport from the settings; the work behind each command              |
| `documents`                  | Feed and report documents, streamed                                               |
| `schemas`                    | Generated models of the report, notification and feed documents, and their reader |
| `adapters`, `apis`, `config` | HTTP, Login with Amazon, rate limiter, token cache; generated clients; settings   |
| `application`                | The ports the generated clients and the transport meet at; the operation request  |
| `domain`                     | Errors, marketplaces, credentials, rate limits, restricted operations             |

The generated packages under `apis` are written by `scripts/generate_apis.py` from the models
vendored in `spec/`, and the document models under `schemas` by `scripts/generate_schemas.py` from
the JSON Schema files there.
[Module reference](docs/systemdesign/module_reference.md) describes each module.

## Further Documentation

- [Module reference](docs/systemdesign/module_reference.md) - the modules, the call path, testing
- [SP-API facts](docs/systemdesign/sp-api-facts.md) - the verified facts about Amazon's API the design rests on
- [Development](docs/development.md) - the developer workflow and make targets
- [Contributor Guide](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)
- [AI Transparency](ai-transparency.md) and [Our Stance on AI](ai-stance.md)

## License

MIT, see [LICENSE](LICENSE). Amazon's Selling Partner API models, which the client is generated
from, are licensed under Apache-2.0 by Amazon.
