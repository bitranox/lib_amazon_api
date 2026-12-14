# lib_amazon_api

<!-- Badges -->
[![CI](https://github.com/bitranox/lib_amazon_api/actions/workflows/default_cicd_public.yml/badge.svg)](https://github.com/bitranox/lib_amazon_api/actions/workflows/default_cicd_public.yml)
[![CodeQL](https://github.com/bitranox/lib_amazon_api/actions/workflows/codeql.yml/badge.svg)](https://github.com/bitranox/lib_amazon_api/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/bitranox/lib_amazon_api/blob/main/LICENSE)
[![Open in Codespaces](https://img.shields.io/badge/Codespaces-Open-blue?logo=github&logoColor=white&style=flat-square)](https://codespaces.new/bitranox/lib_amazon_api?quickstart=1)
[![PyPI](https://img.shields.io/pypi/v/lib_amazon_api.svg)](https://pypi.org/project/lib_amazon_api/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/lib_amazon_api.svg)](https://pypi.org/project/lib_amazon_api/)
[![Code Style: Ruff](https://img.shields.io/badge/Code%20Style-Ruff-46A3FF?logo=ruff&labelColor=000)](https://docs.astral.sh/ruff/)
[![codecov](https://codecov.io/gh/bitranox/lib_amazon_api/graph/badge.svg?token=UFBaUDIgRk)](https://codecov.io/gh/bitranox/lib_amazon_api)
[![Maintainability](https://qlty.sh/badges/041ba2c1-37d6-40bb-85a0-ec5a8a0aca0c/maintainability.svg)](https://qlty.sh/gh/bitranox/projects/lib_amazon_api)
[![security: bandit](https://img.shields.io/badge/security-bandit-yellow.svg)](https://github.com/PyCQA/bandit)

A typed Python client for the whole Amazon Selling Partner API (SP-API), generated from Amazon's own
models.

**Status: released on PyPI; the API follows semantic versioning from 1.0.0.** The
[module reference](https://github.com/bitranox/lib_amazon_api/blob/main/docs/systemdesign/module_reference.md) describes the code as it is.

## Contents

- [Why lib_amazon_api](#why-lib_amazon_api)
- [Features](#features)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [Documentation](#documentation)
- [Architecture](#architecture)
- [Further Documentation](#further-documentation)
- [License](#license)

## Why lib_amazon_api

Amazon describes the SP-API in 73 Swagger 2.0 model files, published in
`amzn/selling-partner-api-models`. Calling an operation well takes more than an HTTP request: a
Login with Amazon access token that expires, a rate and burst per operation that Amazon enforces
with 429 answers, retries that are safe only for some methods, Restricted Data Tokens for the
operations that return personal data, and feed and report content that travels through presigned
URLs outside the API.

lib_amazon_api generates its client code from those model files, vendored in `spec/` at one pinned
commit of Amazon's repository (`spec/PINNED`), so every operation, parameter and model is the one
Amazon publishes at that commit; following a newer commit is a re-sync
(`scripts/sync_models.py --commit <sha>`) and a regeneration. Every generated method calls one
hand-written transport that handles the tokens, the rate limits, the retries, the deadlines and
the Restricted Data Tokens, so calling code deals in typed models and typed errors.

## Features

- **Every SP-API model, as typed Python.** One package per model file Amazon publishes (73 of them):
  a client class with one method per operation, keyword parameters a type checker understands, and
  pydantic models for every request and answer.
- **The transport the SP-API needs.** Login with Amazon access tokens, refreshed before they expire
  and shared between processes through a file cache; client-side rate limits per operation and
  selling partner, taken from the usage plan in Amazon's model where it states one; retries with
  backoff after a 429, and after a 5xx, a failed connection or an answer whose content-encoding
  does not decode for an idempotent method (a failed token request, before the call is sent, for
  every method); a hard deadline per exchange and one
  budget for the whole call; typed errors.
- **Requests checked before they are sent.** An unknown or missing parameter is a `TypeError`, and a
  value outside a limit the model declares (`maxItems`, `maxLength`, `pattern` and the others) a
  `RequestLimitError` naming the field, never the value. Answers are read leniently.
- **Restricted Data Tokens without extra code.** An operation that returns buyer names or addresses is
  sent with a Restricted Data Token, requested from the Tokens API when needed and reused until
  shortly before it expires.
- **Feed and report documents in bounded memory.** Uploads and downloads stream in pieces, GZIP
  content is decompressed on the way, and a report file is replaced only once it is complete.
- **Models for the documents too.** Pydantic models for every JSON report, notification and feed
  schema in Amazon's spec; a JSON report read row by row, an SQS notification read into its model,
  and a listings feed checked message by message before it is uploaded.
- **Paging done for you.** An operation that pages with a token also has an `iter_<operation>_pages`
  method that follows the token to the last page, and stops when an answer names a token it already
  sent, so a cycle of tokens cannot page for ever. Where Amazon's model says the token must be sent
  alone (Reports `getReports`, Feeds `getFeeds`, three A+ Content operations), later pages carry
  only the token and the parameters the model requires.
- **Sandbox and deprecations.** `sandbox = true` sends the calls to Amazon's sandbox hosts; a
  sandbox-only operation called for production is refused before anything is sent. An operation
  the model marks deprecated still works and emits a `DeprecationWarning`.
- **Layered configuration.** Settings from configuration files, a `.env` file and the environment,
  read with [lib_layered_config](https://github.com/bitranox/lib_layered_config); an invalid value
  stops with a `ConfigurationError` that names the key and the reason, never the value.
- **A command line.** `health` checks the credentials, `call` reaches any operation, and
  `asin-for-sku` and `catalog-search` answer two everyday questions; `--json` gives scripts one
  envelope, and the exit code says yes (0), no (1) or error (2).

## Installation

Install it from PyPI with [uv](https://docs.astral.sh/uv/):

```bash
uv tool install lib_amazon_api   # the command line
uv add lib_amazon_api            # in a project
```

The other ways (pip, pipx, uvx, a cooldown against hijacked releases) are in
[docs/installation.md](https://github.com/bitranox/lib_amazon_api/blob/main/docs/installation.md).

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

## Documentation

Each topic has its own page under `docs/`:

| Page                                                                                                                | What it covers                                                                                                                                                            |
|---------------------------------------------------------------------------------------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| [Configuration](https://github.com/bitranox/lib_amazon_api/blob/main/docs/configuration.md)                         | Every key of the `[amazon]` section, the layers it is read from, where the files go on Linux, macOS and Windows, profiles, and how the rate limiter shares Amazon's rate. |
| [Finding your seller id](https://github.com/bitranox/lib_amazon_api/blob/main/docs/finding-your-seller-id.md)       | Where the seller id comes from (not Seller Central's account page) and a script that finds it from your own offers.                                                       |
| [Calling an API](https://github.com/bitranox/lib_amazon_api/blob/main/docs/calling-an-api.md)                       | Package and client names, keyword parameters, how answers are read, every exception and when it is raised, grantless scopes, deprecated operations.                       |
| [Request validation](https://github.com/bitranox/lib_amazon_api/blob/main/docs/request-validation.md)               | The limits from Amazon's models checked before a request is sent, and how `pattern`, `uniqueItems` and `multipleOf` are read.                                             |
| [Restricted Data Tokens](https://github.com/bitranox/lib_amazon_api/blob/main/docs/restricted-data-tokens.md)       | Which calls get a Restricted Data Token, the `[amazon.restricted_data]` settings, report documents, and the errors when the Tokens API refuses.                           |
| [Feed and report documents](https://github.com/bitranox/lib_amazon_api/blob/main/docs/documents.md)                 | Streaming uploads and downloads through presigned URLs, saving a report, retries, resumed downloads and fresh URLs.                                                       |
| [Reading documents into their models](https://github.com/bitranox/lib_amazon_api/blob/main/docs/document-models.md) | JSON reports row by row, SQS notifications, and listings feeds checked message by message.                                                                                |
| [Command line](https://github.com/bitranox/lib_amazon_api/blob/main/docs/command-line.md)                           | The `lib-amazon-api` commands, `--json`, exit codes and tracebacks.                                                                                                       |
| [Integration tests](https://github.com/bitranox/lib_amazon_api/blob/main/docs/integration-tests.md)                 | The tests against Amazon's hosted sandbox, and the read-only tests against a live seller account.                                                                         |
| [Installation](https://github.com/bitranox/lib_amazon_api/blob/main/docs/installation.md)                           | Every way to install the package and its command line.                                                                                                                    |

## Architecture

The package is layered, and `make test` enforces it with an import-linter `layers` contract
(`[tool.importlinter]` in `pyproject.toml`): a module imports only from the layers below its own,
and the modules sharing a layer do not import each other. A `forbidden` contract keeps the
validation, HTTP, file-locking, configuration and CLI libraries out of `application` and `domain`.

| Layer (top to bottom)        | Responsibility                                                                    |
|------------------------------|-----------------------------------------------------------------------------------|
| `__main__`                   | `python -m lib_amazon_api`                                                        |
| `cli`                        | The rich-click commands, the `--json` envelope, exit codes                        |
| `typed_click`                | Strictly typed wrappers for rich-click's decorators                               |
| `composition`, `commands`    | Builds the transport from the settings; the work behind each command              |
| `documents`                  | Feed and report documents, streamed                                               |
| `schemas`                    | Generated models of the report, notification and feed documents, and their reader |
| `restricted_token_issuer`    | Restricted Data Tokens requested through the generated Tokens API client          |
| `adapters`, `apis`, `config` | HTTP, Login with Amazon, rate limiter, token cache; generated clients; settings   |
| `application`                | The ports the generated clients and the transport meet at; the operation request  |
| `domain`                     | Errors, marketplaces, credentials, rate limits, restricted operations             |
| `__init__conf__`             | Package metadata: name, version, URLs                                             |

The generated packages under `apis` are written by `scripts/generate_apis.py` from the models
vendored in `spec/`, and the document models under `schemas` by `scripts/generate_schemas.py` from
the JSON Schema files there.
[Module reference](https://github.com/bitranox/lib_amazon_api/blob/main/docs/systemdesign/module_reference.md) describes each module.

## Further Documentation

- [Module reference](https://github.com/bitranox/lib_amazon_api/blob/main/docs/systemdesign/module_reference.md) - the modules, the call path, testing
- [SP-API facts](https://github.com/bitranox/lib_amazon_api/blob/main/docs/systemdesign/sp-api-facts.md) - the verified facts about Amazon's API the design rests on
- [Development](https://github.com/bitranox/lib_amazon_api/blob/main/docs/development.md) - the developer workflow and make targets
- [Contributor Guide](https://github.com/bitranox/lib_amazon_api/blob/main/CONTRIBUTING.md)
- [Changelog](https://github.com/bitranox/lib_amazon_api/blob/main/CHANGELOG.md)
- [AI Transparency](https://github.com/bitranox/lib_amazon_api/blob/main/ai-transparency.md) and [Our Stance on AI](https://github.com/bitranox/lib_amazon_api/blob/main/ai-stance.md)

## License

MIT, see [LICENSE](https://github.com/bitranox/lib_amazon_api/blob/main/LICENSE). Amazon's Selling Partner API models, which the client is generated
from, are licensed under Apache-2.0 by Amazon.
