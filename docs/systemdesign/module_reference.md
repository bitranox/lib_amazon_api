# Module Reference: lib_amazon_api

## Status

In development, not released.

## Links & References

**Repository:** https://github.com/bitranox/lib_amazon_api
**Documentation:** README.md, CONTRIBUTING.md, CHANGELOG.md, docs/systemdesign/sp-api-facts.md,
docs/plans/2026-12-10-lib-amazon-api-design.md
**Related Files:**

* src/lib_amazon_api/apis/ (generated clients, one package per model file, and `_runtime.py`)
* src/lib_amazon_api/composition.py (builds the transport and the document transfer)
* src/lib_amazon_api/config.py (the `[amazon]` settings)
* src/lib_amazon_api/documents.py (feed and report documents)
* src/lib_amazon_api/commands.py, src/lib_amazon_api/cli/ (the command line: `__init__.py` the root
  group, `info` and `main`, `sp_api.py` the SP-API commands)
* src/lib_amazon_api/adapters/ (HTTP, Login with Amazon, rate limiter, token cache, Restricted Data Tokens)
* src/lib_amazon_api/application/ (operation descriptions and ports)
* src/lib_amazon_api/domain/ (errors, credentials, marketplaces, rate limits, restricted operations)
* scripts/generate_apis.py, scripts/generate/ (the generator), spec/ (Amazon's models at a pinned commit)

---

## Problem Statement

The SP-API is 73 Swagger model files, each an API family with its own version, plus rules the models
do not state: a Login with Amazon access token on every call, a Restricted Data Token for calls that
return personal data, per-operation rate limits that differ from the models in places, a sandbox with
its own hosts, and documents that travel through presigned URLs outside the API. A client written by
hand drifts from Amazon's models; a client generated without the rules fails on the first real call.

---

## Solution Overview

1. **Generated clients** - `scripts/generate_apis.py` writes one package per model file from the
   models vendored in `spec/`; `--check` reports drift. The generated code is typed end to end.
2. **One transport** - every generated client sends through `OperationTransport.call`; the
   transport adds the token, the headers, the rate limit, the retries and the typed errors.
3. **Settings at the boundary** - the `[amazon]` section is validated once into `AmazonSettings`;
   everything after reads typed fields.
4. **Streams for documents** - feed and report content is moved in pieces, never held whole.
5. **A thin command line** - `commands.py` holds the work and prints nothing; `cli` parses,
   renders and maps the outcome to an exit code.

---

## Architecture Integration

**Layer Structure (top to bottom, enforced by import-linter):**
```
cli
composition | commands
documents
adapters | apis | config
application
domain
```

**Data Flow of one call:**
1. A generated method checks its keyword arguments (`check_params`), builds an `OperationRequest`
   with `RequestBuilder` and hands it to the transport.
2. `SpApiTransport.call` waits for the rate limiter, takes the access token (or the Restricted
   Data Token for a restricted operation), and sends through the `HttpSender` under a hard deadline.
3. A 2xx answer goes back to the method, which decodes it into the generated response model; a
   401/403 renews the token once; a 429 (and, for an idempotent method, a 5xx or a connection that
   failed before an answer arrived) is retried with backoff;
   anything else raises a typed error. An answer's `x-amzn-RateLimit-Limit` header moves the
   operation's bucket to the rate it states, never below `MIN_OBSERVED_RATE` (0.0056 per second,
   the lowest rate Amazon documents); a lower header is clamped and warned once per operation.
4. The whole call, steps 2 and 3 with every retry included, runs under one `CallBudget` of
   `[amazon.http] call_timeout` seconds (default 600): a limiter wait or a backoff that would reach
   its end raises `CallTimeoutError` (a `RequestTimeoutError`) at once, without sleeping, and each
   exchange, the Login with Amazon and Tokens API requests included, gets
   `min(request_timeout, what is left)`. Each page of a pager is one call.

**Dependencies:**
* **Runtime:** httpx2 (HTTP), pydantic (models), lib_layered_config (settings), filelock (token
  cache), rich-click and lib_cli_exit_tools (command line), typing-extensions, rtoml.
* **Development:** pytest, ruff, pyright, import-linter, bandit, pip-audit (the `[dev]` extra).

---

## Core Components

### `apis` (generated clients)

**Purpose:** one package per model file, `apis/<api>_<version>/` with `__init__.py` (exports the
client), `client.py` and `models.py`. Each client method takes keyword arguments typed by a
`TypedDict` and returns a pydantic model; a paged operation also has `iter_<operation>_pages`.

**Naming:** the client is `<Api>Client`; when more than one version of an API is generated, every one
of them is `<Api><Version>Client` (`OrdersV0Client`, `Orders20260101Client`).

**Runtime support:** `apis/_runtime.py` holds `RequestModel` (extra fields refused), `ResponseModel`
(every field optional, unknown fields kept, enum fields open, so an answer missing a required
field or carrying a newer field or enum value still decodes; its `required_in_requests__` names
the fields the model requires, `enums_in_requests__` maps each enum field to its enum, and
`extra_in_requests__` says whether the model allows undeclared fields), `OpenEnum`, `AmazonDatetime`
(the date-time type of response fields: ISO 8601, or Amazon's `Mon Oct 28 18:49:32 UTC 2019` form read
with a fixed English name table, never the locale, as an aware UTC datetime; a weekday that
contradicts the date, a day that does not exist, another zone word than `UTC` and surrounding
whitespace are refused; request models and parameters keep the plain `datetime`), `RequestBuilder`
(`json_body` refuses a body in which a `ResponseModel` lacks a required field, carries an unknown
field, or holds a value its enum does not have, at any depth),
`Limits` and `check_limits` (the limits a model declares on a value: item counts, lengths in code
points, number ranges with exclusive bounds, a pattern run by pydantic-core's Rust regex engine,
and the limits of each item; every builder method takes `limits=`, and `json_body` checks each
model's `limits_in_requests__`, a table both `RequestModel` and `ResponseModel` carry, in the same
walk as the three body rules, which win when a body breaks both),
`check_params`, `decode_model`, `warn_deprecated` and `pager_warned` (a deprecated operation
warns the line that called it; its pager warns once) and `UnexpectedResponseError`. It raises
`lib_amazon_api.domain.errors.ParameterValueError` for a value it cannot send, and its subclass
`RequestLimitError` (operation, field, limit; never the value) for one outside a declared limit.
Generated clients pass each limited parameter its entry of a per-operation `_<METHOD>_LIMITS`
table; a model only answers carry gets an empty `limits_in_requests__`, and answers are never
checked against limits.

---

### `composition`

**Purpose:** the one place that picks concrete adapters.

* `create_transport(settings, *, scope=None, overrides=None) -> SpApiTransport` - the transport for a
  refresh token or a grantless `scope`; with Restricted Data Tokens enabled it wraps a
  `RestrictedDataTokenProvider` fed by the Tokens API (`TokensApiIssuer`); with `sandbox = true` the
  token is requested from the region's production host (same access token), while the call itself
  goes to the sandbox. `TransportOverrides` replaces endpoints (`production_endpoint` is that
  production host), clock, jitter or rate limiter (tests use it; an http URL is accepted only for a
  loopback host).
* `create_document_transfer(settings) -> HttpxDocumentTransfer` - moves document content.
* `shared_rate_limiter(*, sandbox)` - the process-wide limiter.

---

### `config`

**Purpose:** read the `[amazon]` section through lib_layered_config and validate it.

* `load_settings(config=None) -> AmazonSettings`; `settings_from_section(section)`.
* `AmazonSettings` with `TokenCacheSettings`, `HttpSettings`, `RestrictedDataSettings`.
* `ConfigurationError` names the key and the reason, never the value.

---

### `documents`

**Purpose:** feed and report documents through their presigned URLs.

* `FeedDocuments(feeds=, transfer=)`: `upload(source, *, content_type, size=None) -> str` (the feed
  document id), `result_chunks(id)`, `save_result(id, target) -> int`.
* `ReportDocuments(reports=, transfer=)`: `chunks(id)`, `save(id, target) -> int`.
* `gunzip_chunks(chunks)` - multi-member GZIP, at most 64 KiB of output per step.

---

### `commands` and `cli`

**Purpose:** the command line. `commands` has `health`, `call_operation`, `asins_for_sku`,
`catalog_search` and `api_names`, each over a transport, returning data and raising `CommandError`
for unusable input. `cli` (a package) has the root group with `info` (the package metadata), the
exit codes `EXIT_YES` (0), `EXIT_NO` (1), `EXIT_ERROR` (2) and `main(argv, *, environment=None)`,
which takes a `CliEnvironment` (settings source and transport factory, None for the production
ones) for tests. The SP-API commands `health`, `call`, `asin-for-sku` and `catalog-search` and the
`--json` envelope are in `cli.sp_api`; the root group holds a stand-in for each that carries only
the first paragraph of its help, and imports `cli.sp_api` through `importlib` by its literal name
the first time one of them runs or shows its own help (a compiler that follows imports, Nuitka,
finds it). So `--version`, `--help` and `info` import neither the SP-API commands nor the
composition, configuration and generated clients they need (`tests/test_cli.py` checks that in a
fresh interpreter).

---

### `adapters`

* `sp_api_transport` - `SpApiTransport` (`call`, `close`, context manager), `TokenSources`,
  `TransportTarget` (with `call_timeout`, default `DEFAULT_CALL_TIMEOUT`), `RetryPolicy`,
  `build_user_agent`.
* `call_budget` - `CallBudget` (`remaining`, `allow_wait`, `ensure_left`, `exchange_timeout`),
  `call_budget(clock, *, operation, seconds)` (opens one for a `with` block, cut to an enclosing
  call's remainder), `active_budget()`; held in a context variable, so the token requests behind the
  ports and the Tokens API call through a second transport are bounded too.
* `lwa` - `LwaTokenClient` (one token request), `LwaTokenProvider` (keeps the token, shares it
  through the cache, renews it `refresh_margin` seconds before expiry).
* `restricted_tokens` - `RestrictedDataTokenProvider`, one cached token per method and path template.
* `rate_limiter` - `RateLimiter`, a token bucket per caller identity and operation, plus an
  application-wide bucket where Amazon's page names one; `parse_rate_header`.
* `token_cache` - `JsonFileTokenCache`, one JSON file under a file lock.
* `http` - `HttpxSender`; `deadline` - `call_with_deadline`, `validate_timeout`.
* `documents_http` - `HttpxDocumentTransfer` (PUT with content-length, raw streamed GET).
* `urls` - `is_https_or_loopback`; `wire` - boundary models for LWA answers, error bodies, cache entries;
  `clock` - `SystemClock`.

---

### `application`

**Purpose:** what an operation is (`OperationSpec`, `OperationRequest`, `HttpRequest`, `RawResponse`)
and the ports: `OperationTransport`, `HttpSender`, `AccessTokenSource`, `TokenCache`, `Clock`,
`RestrictedTokenSource`, `RestrictedTokenIssuer`, `DocumentTransfer`.

---

### `domain`

**Purpose:** framework-free types: the error family (`AmazonApiError` and its subclasses, plus
`ParameterValueError`, a `ValueError` for input refused before sending, and its subclass
`RequestLimitError` for a value outside a limit the model declares), credentials
(`LwaCredentials`, `LwaGrant`, `AccessToken`, `GrantlessScope`), marketplaces (`Region`,
`Marketplace`, `MARKETPLACES`, `resolve_marketplace`), rate limits (`RateLimitSpec`, `TokenBucket`)
and the restricted operations (`RESTRICTED_OPERATIONS`, a read-only mapping keyed by `OperationKey`,
`DataElement`, `restricted_operation`).

---

## Implementation Details

**Rate limits:** each generated operation carries a `RateLimitSpec` read from the model's
description, overridden by a table from Amazon's rate-limit pages where they disagree or the model
is silent (sp-api-facts.md section 4). The sandbox uses 5 requests per second, burst 15.

**Retries:** equal-jitter backoff, `min(cap, base * 2**(n-1))` halved plus a random share of the
other half. A timeout is never retried. A backoff or limiter wait that would reach the end of the
call budget is refused before it starts (a wait ending exactly at the budget's end counts as
reaching it); a backoff refused that way raises `CallTimeoutError` from the failure it would have
retried. A lock another thread holds while it fetches a token is not timed; the waiting call checks
its budget again before it sends.

**Restricted Data Tokens:** asked for per method and path template (`/orders/v0/orders/{orderId}`),
so one token serves every order; `getReportDocument` is sent with one only when
`[amazon.restricted_data] report_documents` is true (a token for its path, no data elements). In the
sandbox the token is requested from the region's production host.

**Documents:** a document whose `compressionAlgorithm` is GZIP is decompressed on the fly; `save`
writes to a file beside the target with a random name (`.<name>.<random>.part`, created exclusively,
mode 0600 on POSIX, which the replaced target then has too; on Windows the file takes its folder's
access list) and replaces the target only when complete.

**Generator:** `build_file` renders the three modules of one model file; all modules are formatted
by one `ruff check --select I,RUF022 --fix` and one `ruff format` run over a temporary copy of the
project layout.

---

## Testing Approach

* Real local sockets: `tests/sp_api_fakes.py` runs scripted HTTP servers; the transport, documents,
  CLI and README tests talk to them through the production code.
* `tests/test_readme.py` runs every README example and command line against those fakes.
* `tests/test_generated_packages.py` regenerates every package and compares it with the files on
  disk; `tests/test_sandbox_examples.py` round-trips every example in Amazon's models.
* `tests/test_documents.py` measures peak memory of a download and an upload at two sizes in a fresh
  interpreter.
* Doctests run via `--doctest-modules`. Coverage gate: `fail_under = 85`.
* `tests/integration/` (markers `integration` and `local_only`, run by `make testintegration`)
  calls Amazon's hosted sandbox with a sandbox application's credentials (README, "Integration
  tests"): every static sandbox entry through the generated client (`sandbox_cases.py` builds the
  calls from the generator's own reading of the models; `sandbox_known.py` lists the entries the
  sandbox answers differently, as strict `xfail`), the FBA Inventory dynamic sandbox, `health` and
  `catalog-search` through `main()`, and a report download with its storage headers. No production
  host is called.

---

## Known Limitations & Future Enhancements

* Live tests run against the hosted sandbox only. Restricted Data Tokens, which a sandbox call
  takes from the production Tokens API, and every production call are untested (backlog item [50]).
* The JSON Schema payloads in `spec/schemas/` (feed, report and notification documents) are not
  typed (backlog item [70]).
* A document transfer has a deadline per socket operation, not for the whole transfer.

---

## Security Considerations

* Credentials are `SecretStr`, redacted in every representation; `ConfigurationError` never quotes a
  value.
* The SP-API and LWA hosts are not configuration keys (a `.env` above the working directory could
  otherwise redirect the credentials); http is accepted only for a loopback host.
* A storage refusal names the HTTP status only, so a presigned URL never reaches a message.
* `call` imports only generated packages by their exact name.

---

## Quick Reference

```python
from lib_amazon_api.apis.sellers_v1 import SellersClient
from lib_amazon_api.composition import create_transport
from lib_amazon_api.config import load_settings

with create_transport(load_settings()) as transport:
    answer = SellersClient(transport).get_marketplace_participations()
```

```bash
lib-amazon-api health --json
lib-amazon-api call orders_v0 getOrder --param order_id=123-1234567-1234567
```
