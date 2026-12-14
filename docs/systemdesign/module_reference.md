# Module Reference: lib_amazon_api

## Status

Released on PyPI; the API follows semantic versioning from 1.0.0.

## Links & References

**Repository:** https://github.com/bitranox/lib_amazon_api
**Documentation:** README.md, docs/*.md, CONTRIBUTING.md, CHANGELOG.md, docs/systemdesign/sp-api-facts.md
**Related Files:**

* src/lib_amazon_api/apis/ (generated clients, one package per model file, and `_runtime.py`)
* src/lib_amazon_api/schemas/ (generated models of the report, notification and feed documents, and
  their registry)
* src/lib_amazon_api/composition.py (builds the transport and the document transfer)
* src/lib_amazon_api/config.py (the `[amazon]` settings)
* src/lib_amazon_api/documents.py (feed and report documents)
* src/lib_amazon_api/commands.py, src/lib_amazon_api/cli/ (the command line: `__init__.py` the root
  group, `info` and `main`, `sp_api.py` the SP-API commands)
* src/lib_amazon_api/adapters/ (HTTP, Login with Amazon, rate limiter, token cache, Restricted Data Tokens)
* src/lib_amazon_api/application/ (operation descriptions and ports)
* src/lib_amazon_api/domain/ (errors, credentials, marketplaces, rate limits, restricted operations,
  and `documents.py`: `DocumentLimits`, the document size limits)
* scripts/generate_apis.py, scripts/generate_schemas.py, scripts/generate/ (the generator), spec/
  (Amazon's models and JSON Schema files at a pinned commit)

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
__main__
cli
typed_click
composition | commands
documents
schemas
restricted_token_issuer
adapters | apis | config
application
domain
__init__conf__
```

A second import-linter contract (`forbidden`) keeps third-party frameworks out of `domain` and
`application`: pydantic, pydantic_core, httpx2, filelock, lib_layered_config, lib_log_rich,
rich_click, click, rich and lib_cli_exit_tools.

**Data Flow of one call:**
1. A generated method checks its keyword arguments (`check_params`), builds an `OperationRequest`
   with `RequestBuilder` and hands it to the transport.
2. `SpApiTransport.call` waits for the rate limiter, takes the access token (or the Restricted
   Data Token for a restricted operation), and sends through the `HttpSender` under a hard deadline.
   The sender reads at most `MAX_ANSWER_BYTES` (32 MiB, after the content-encoding is undone) of an
   answer and refuses a larger one as a `NetworkError` whose `transient` is False, never sent
   again; after a timeout its worker stops reading at the next piece the peer sends.
3. A 2xx answer goes back to the method, which decodes it into the generated response model; a
   401/403 renews the token it was sent with, once (a token fetched after a refusal is kept and not
   renewed again; the shared cache entry is removed only while it still holds the refused token,
   and until a new token is in hand an entry still holding it is passed over); a 429 (and, for an
   idempotent method, a 5xx, a connection that failed before an answer arrived, or an answer whose
   content-encoding did not decode, the last two a `NetworkError`) is retried with backoff;
   anything else raises a typed error. An answer's `x-amzn-RateLimit-Limit` header moves the
   operation's bucket to the rate it states, never below `MIN_OBSERVED_RATE` (0.0056 per second,
   the lowest rate Amazon documents); a lower header is clamped and warned once per operation. A
   header that is not a plain decimal number, or states more than `MAX_OBSERVED_RATE` (1000 per
   second), is ignored.
4. The whole call, steps 2 and 3 with every retry included, runs under one `CallBudget` of
   `[amazon.http] call_timeout` seconds (default 600): a limiter wait or a backoff that would reach
   its end raises `CallTimeoutError` (a `RequestTimeoutError`) at once, without sleeping, and each
   exchange, the Login with Amazon and Tokens API requests included, gets the smaller of its own
   timeout (`request_timeout`, or `lwa_timeout` for a Login with Amazon request) and what is left.
   Each page of a pager is one call.

**Dependencies:**
* **Runtime:** httpx2 (HTTP), pydantic (models), lib_layered_config (settings), filelock (token
  cache), rich-click and lib_cli_exit_tools (command line), typing-extensions, rtoml.
* **Development:** pytest, ruff, pyright, import-linter, bandit, pip-audit (the `[dev]` extra).

---

## Core Components

### `apis` (generated clients)

**Purpose:** one package per model file, `apis/<api>_<version>/` with `__init__.py` (exports the
client), `client.py` and `models.py`; `apis.api_names()` lists the packages (the CLI's `call` and the
`[amazon.rate_limit]` override check read it). Each client method takes keyword arguments typed by a
`TypedDict` and returns a pydantic model; a paged operation also has `iter_<operation>_pages`,
which ends on an answer without a next-page token or with one it already sent (a set of the sent
tokens, one short string per page).

**Naming:** the client is `<Api>Client`; when more than one version of an API is generated, every one
of them is `<Api><Version>Client` (`OrdersV0Client`, `Orders20260101Client`).

**Runtime support:** `apis/_runtime.py` holds `RequestModel` (extra fields refused), `ResponseModel`
(every field optional, unknown fields kept as JSON values without NaN or infinity, enum fields
open, so an answer missing a required field or carrying a newer field or enum value still decodes;
its `required_in_requests__` names
the fields the model requires, `enums_in_requests__` maps each enum field to its enum, and
`extra_in_requests__` says whether the model allows undeclared fields), `OpenEnum`, `AmazonDatetime`
(the date-time type of response fields: ISO 8601, or Amazon's `Mon Oct 28 18:49:32 UTC 2019` form read
with a fixed English name table, never the locale, as an aware UTC datetime; a weekday that
contradicts the date, a day that does not exist, another zone word than `UTC` and surrounding
whitespace are refused; request models and parameters keep the plain `datetime`), `AmazonDecimal`
(the type of the number definitions Amazon names `BigDecimal`, `BigDecimalType` or `Decimal`: a
`Decimal`, dumped as a JSON number. A JSON number this library writes carries at most 15
significant digits within a double's range, so one it would change is refused, never rounded: a
dump (`model_dump_json`, `to_jsonable_python`) raises naming `<Model>.<field>`, and a request body
holding one, or a non-finite one, is refused before it is sent; `model_dump()` in Python keeps every
digit. The check costs the same whatever the exponent), `FiniteJsonValue` (a JSON value without NaN
or infinity: the type of free-form fields and of undeclared fields; `NaN`, `Infinity` or a number
past a double's range, such as `1e400`, is refused wherever it stands, as a float field refuses
it), `RequestBuilder`
(`json_body` refuses a body in which a `ResponseModel` lacks a required field, carries an unknown
field, or holds a value its enum does not have, at any depth),
`Limits` and `check_limits` (the limits a model declares on a value: item counts, unique items
compared as JSON values in one pass over a dict of keys, lengths in code points, number ranges
with exclusive bounds, a step (`multipleOf`) compared as exact fractions of the decimal text, a
pattern run by pydantic-core's Rust regex engine, and the limits of each item; every builder method takes `limits=`, and `json_body` checks each
model's `limits_in_requests__`, a table both `RequestModel` and `ResponseModel` carry, in the same
walk as the three body rules, which win when a body breaks both),
`check_params`, `check_request_body` (the same body check for one value, outside a builder),
`Scalar` (the types a parameter value may have) and `encode_scalar` (its text form), `decode_model`
and `decode_adapter` (an answer whose schema is a model, or a list, map or scalar), with
`decode_exact_model` and `decode_exact_adapter` for an operation whose answer can hold an
`AmazonDecimal` (each number with a fraction keeps its text beside the float, and an
`AmazonDecimal` field takes its decimal from the text, so no digit is lost on the way through a
float; every other field and every undeclared field gets the float `decode_model` gives, so a dump
writes it alike; they refuse what the other two refuse, in the same words: `worded_for_json` words
a refusal of a parsed JSON tree as pydantic words one of the text), `warn_deprecated`
and `pager_warned` (a deprecated operation warns the line that called it; its pager warns once). It
re-exports `UnexpectedResponseError`, which the decoders raise for an answer that does not fit.
It raises `lib_amazon_api.domain.errors.ParameterValueError` for a value it cannot send, and its
subclass `RequestLimitError` (operation, field, keyword as a `LimitKeyword`, bound; never the value) for one outside a declared
limit; `json_body` raises `TypeError` for a body that breaks one of the three body rules and
`RequestLimitError` for one outside a limit.
Generated clients pass each limited parameter its entry of a per-operation `_<METHOD>_LIMITS`
table; a model only answers carry gets an empty `limits_in_requests__`, and answers are never
checked against limits.

---

### `schemas` (generated document models)

**Purpose:** one module per JSON Schema (draft-07) file in `spec/schemas/`:
`schemas/reports/` (22), `schemas/notifications/` (26) and `schemas/feeds/` (3). Each module's
docstring names its document class. `schemas/_registry.py` (generated) maps a report type (plus
`Audience` for the coupon report, which has a seller and a vendor shape), a notification type plus
payload version, and a feed type plus `FeedDocument` to a `SchemaEntry`, whose `load()` imports the
one module; reading the registry imports none. `schemas/_entries.py` holds the row types and
`Audience`. The package exports `parse_document`, `iter_rows`, `report_model`, `parse_notification`,
`notification_model`, `Notification`, `NotificationEnvelope`, `NotificationMetadata` (who the
notification was published for, and when), `listings_feed_json`, `LISTINGS_FEED_TYPE`
(`JSON_LISTINGS_FEED`) and `LISTINGS_FEED_CONTENT_TYPE` (`application/json; charset=UTF-8`),
`DocumentPart` and `Audience`.

**Policy per file:** a document the caller builds (the listings feed and the listings feed message)
gets `RequestModel` classes: unknown fields refused, strict enums, required fields required, a
`const` as a `Literal` that defaults to its one value, and a `oneOf` as a union discriminated on
`operationType`. Every other document (reports, notifications, the feed processing report) is
parsed only and gets `ResponseModel` classes, like an API answer.

**Generator:** `scripts/generate_schemas.py` (`--check` reports drift) runs the same converter as the
API models in its JSON Schema dialect: type arrays with `null`, one-entry list-form `items`, a
`oneOf` of `const` branches, an `anyOf` merged into one model, `minProperties`, an array without
`items` and a required name without a property read as any JSON value; `contains` is not read
(refused in a document the caller builds); `title`, `$id`, `default`, `examples` and Amazon's
placeholder description never reach a name, a default or a docstring. The registry rows and the
evidence each rests on are hand-kept in `scripts/generate/schema_types.py`.

**Reading and writing (hand-written, exported from `lib_amazon_api.schemas`; no model is):**

* `_reading.py`: `iter_rows(chunks, *, model, charset=None, limits=None) -> Iterator[DocumentPart]`
  scans the JSON bytes as they arrive (nesting depth, strings, an escape split across pieces) and
  validates each element of a root array as its row model, each other root member whole, in
  document order; `DocumentPart(name, value)` names the root model's attribute (an undeclared member
  keeps its JSON name and is read as JSON values). `parse_document(chunks, *, model, ...)` counts the
  bytes against `DocumentLimits.max_document_bytes` while reading, then validates once. `iter_rows`
  parses with `pydantic_core.from_json(cache_strings=False)` plus `validate_python`;
  `parse_document` validates straight from the text (`validate_json`, no JSON tree held beside the
  model) unless the text holds the word `NaN` or `Infinity` anywhere, which `validate_json` would
  let through in an undeclared member, and then reads it as `iter_rows` does. Both refuse `NaN` and
  `Infinity` anywhere and raise `DocumentError` naming the row and field, never a value. Charset: UTF-8, ASCII or none read as
  they are; a single-byte charset from `_SINGLE_BYTE_CHARSETS` (ISO-8859-x, windows-125x, the DOS
  code pages, KOI8, the Mac code pages and a few more) decoded, by `iter_rows` row by row and by
  `parse_document` whole; any other charset refused with `DocumentError`.
  `report_model(report_type, *, audience=None)` looks up the registry.
* `_notifications.py`: `parse_notification(body) -> Notification(envelope, document)`; the
  `NotificationEnvelope` accepts both spellings (`AliasChoices`), `notification_model(type, *, payload_version)`
  takes a row naming the payload version, as its own or as one of its `extra_payload_versions`,
  before a row that names none; no row means `document is None`. Extra versions are hand-kept in
  `schema_types.py` where Amazon's documentation names a version the schema file does not
  (`FEED_PROCESSING_FINISHED` and `REPORT_PROCESSING_FINISHED`: file 2020-09-04, docs 1.0); the
  generator refuses rows that one (type, version) pair would select twice.
* `_problems.py`: what both readers above share: `strict_json(text)`, their one JSON parse
  (`pydantic_core.from_json` without a string cache and refusing `NaN` and `Infinity`), and
  `problems(error)`, their refusal text: the first `domain.errors.SHOWN_PROBLEMS` (3) problems, each
  rendered by `domain.errors.problem_line`, then `; and N more`.
* `_feeds.py`: `listings_feed_json(header, *, messages)` yields the header, then one piece per message,
  each validated into the feed's own model (`from_attributes`, so single-message-schema models and
  mappings pass) and checked with `apis._runtime.check_request_body`; the 1 to 25,000 message count
  is checked as the messages go by.

The limits are `domain.documents.DocumentLimits`, built from `[amazon.documents]` and carried by the
document transfer to `ReportContent`.

---

### `composition`

**Purpose:** the one place that picks concrete adapters.

* `create_transport(settings, *, scope=None, overrides=None) -> SpApiTransport` - the transport for a
  refresh token or a grantless `scope`; with Restricted Data Tokens enabled it wraps a
  `RestrictedDataTokenProvider` fed by the Tokens API (`restricted_token_issuer.TokensApiIssuer`, which the provider tells the
  called operation: a 401/403 with a fresh access token or a 400 from the Tokens API becomes
  `AuthenticationError.restricted_token_refused` or `ApiError.restricted_token_refused`, naming that
  operation, the causes and Amazon's answer); with `sandbox = true` the
  token is requested from the region's production host (same access token), while the call itself
  goes to the sandbox. `TransportOverrides` replaces endpoints (`production_endpoint` is that
  production host), clock, jitter or rate limiter (tests use it; an http URL is accepted only for a
  loopback host).
* `create_document_transfer(settings, *, overrides=None) -> HttpxDocumentTransfer` - moves document
  content, each socket operation bounded by `[amazon.documents] socket_timeout`; a presigned URL
  must be https, plain http to a loopback host only when `overrides.endpoint` is itself one.
* `create_document_policy(settings, *, overrides=None) -> DocumentPolicy` - the `[amazon.documents]`
  retries (a `RetryPolicy`) and parse limits, with a clock (`overrides` gives the clock and jitter).
* `shared_rate_limiter(*, sandbox, policy=None)` - the process-wide limiter, one per sandbox flag
  and `[amazon.rate_limit]` policy; `create_transport` refuses an override key that names no
  operation of a generated client (it imports that one client module to look).

---

### `config`

**Purpose:** read the `[amazon]` section through lib_layered_config and validate it.

* `load_settings(config=None) -> AmazonSettings`; `settings_from_section(section)`.
* `get_config(*, profile=None, start_dir=None)` reads every layer (cached per profile and start
  directory; the app, host and user file places per OS are in docs/configuration.md, "Where the
  configuration files go"); `get_default_config_path()` names the bundled `defaultconfig.toml`;
  `default_token_cache_path()` is the per-user token cache file used when `[amazon.token_cache]
  path` is empty.
* `AmazonSettings` with `TokenCacheSettings`, `HttpSettings`, `DocumentSettings`, `RestrictedDataSettings`,
  `RateLimitSettings` (with `RateOverrideSettings`; its `policy` is the domain `RatePolicy`).
  `marketplace_ids` holds the stores resolved to `Marketplace` values when the settings load (a
  dump writes their ids); a text setting that is not set (`client_id`, `client_secret`,
  `refresh_token`, `seller_id`, `application`) is None, never an empty string.
* `ConfigurationError` names the key and the reason, never the value.

---

### `documents`

**Purpose:** feed and report documents through their presigned URLs.

* `DocumentPolicy` (retry, limits, clock): how the helpers retry a transfer and bound a typed parse,
  taken apart from the transfer so a transfer of the caller's own keeps the configured values.
* `FeedDocuments(feeds=, transfer=, policy=)`: `upload(source, *, content_type, size=None) -> str` (the feed
  document id), `result_chunks(id)`, `save_result(id, *, target) -> int`.
* `ReportDocuments(reports=, transfer=, policy=)`: `download(id) -> ReportContent`, `chunks(id)`,
  `save(id, *, target) -> int`. `ReportContent` carries the storage answer's `content_type` and
  `charset` (`charset_of(header)`, None when absent), iterates the content and `save(target)`s it;
  `parse(model)` and `rows(model)` read a JSON report through `schemas` with that charset and the
  policy's `limits`. `FeedDocuments.upload_listings_feed(header, *, messages)` uploads
  `listings_feed_json` with content type `application/json; charset=UTF-8`.
* `gunzip_chunks(chunks)` - multi-member GZIP, at most 64 KiB of output per step.
* Retries below the decompression: a download continues from the next byte (`Range`, or the whole
  document with the bytes already read dropped), with a fresh URL from `getReportDocument` /
  `getFeedDocument` once it is `URL_REUSE_SECONDS` (240) old or after a 403; an upload is sent again
  to the same URL only while it is younger than that, never to a second feed document; a 403 on an
  upload (an expired URL) is refused at once with the same "call upload() again" message.

---

### `commands` and `cli`

**Purpose:** the command line. `commands` has `health`, `call_operation`, `asins_for_sku`,
`catalog_search`, each over a transport, returning data (`MarketplaceStatus`,
`ListingAsin`, `CatalogMatch`) and raising `CommandError` for unusable input; `call_operation` takes
`CommandParam` (`NAME=VALUE`, the value still text), and `marketplace_ids(settings, *, given)` and
`seller_id(settings, *, needed_by=...)` resolve a command's marketplaces and seller id. `cli` (a package) has the root group with `info` (the package metadata), the
exit codes `EXIT_YES` (0), `EXIT_NO` (1), `EXIT_ERROR` (2) and `main(argv, *, environment=None)`,
which takes a `CliEnvironment` (settings source and transport factory, None for the production
ones) for tests. The SP-API commands `health`, `call`, `asin-for-sku` and `catalog-search` and the
`--json` envelope (ASCII, `ensure_ascii=True`; `info` takes no `--json`) are in `cli.sp_api`; the
root group holds a stand-in for each SP-API command that carries only
the first paragraph of its help, and imports `cli.sp_api` through `importlib` by its literal name
the first time one of them runs or shows its own help (a compiler that follows imports, Nuitka,
finds it). So `--version`, `--help` and `info` import neither the SP-API commands nor the
composition, configuration and generated clients they need (`tests/test_cli.py` checks that in a
fresh interpreter). While a command runs, `main` lets a stdout or stderr that cannot encode every
character write one it lacks as a backslash escape instead of raising `UnicodeEncodeError`
(`_escaping_streams`).

---

### `restricted_token_issuer`

**Purpose:** `TokensApiIssuer`, the `RestrictedTokenIssuer` port over the generated Tokens API
client: one `createRestrictedDataToken` request per resource, the token's lifetime counted from
before the request (`expiresIn`, one hour when absent, refused outside 1 to `MAX_TOKEN_LIFETIME`
seconds), and a 401/403/400 refusal turned into one that names the called operation. Its own
layer, between `schemas` and the generated clients: it sends through a client, and only the
composition root builds it.

### `adapters`

* `sp_api_transport` - `SpApiTransport` (`call`, `close`, context manager), `TokenSources`,
  `TransportTarget` (with `call_timeout` and an `application.retry.RetryPolicy`), `build_user_agent`.
  The adapters take every setting as a value with no default of their own (`RetryPolicy`, `TransportTarget`,
  `LwaTokenProvider`, `RestrictedDataTokenProvider`, `JsonFileTokenCache`): `config` holds the one
  default per key, and `composition` passes it on.
* `call_budget` - `CallBudget` (`remaining`, `allow_wait`, `ensure_left`, `exchange_timeout`),
  `call_budget(clock, *, operation, seconds)` (opens one for a `with` block, cut to an enclosing
  call's remainder), `active_budget()`; held in a context variable, so the token requests behind the
  ports and the Tokens API call through a second transport are bounded too.
* `lwa` - `LwaTokenClient` (one token request), `LwaTokenProvider` (keeps the token, shares it
  through the cache, renews it `refresh_margin` seconds before expiry).
* `restricted_tokens` - `RestrictedDataTokenProvider`, one cached token per method and path template.
* `freshness` - `refresh_margin_from`, `is_fresh`: the refresh-margin rule both token providers keep.
* `rate_limiter` - `RateLimiter`, a token bucket per caller identity and operation, plus an
  application-wide bucket where Amazon's page names one, under a `RatePolicy`; `parse_rate_header`.
* `token_cache` - `JsonFileTokenCache`, one JSON file under a file lock; `files` - `atomic_write`
  (a temporary file beside the target, renamed over it), used by the token cache and the document saves.
* `http` - `HttpxSender` (an answer read up to `MAX_ANSWER_BYTES`), `pooled_client`,
  `request_failure`; `deadline` - `call_with_deadline`, `validate_timeout`.
* `documents_http` - `HttpxDocumentTransfer` (PUT with content-length, raw streamed GET from a
  `start` byte: `Range`, a 206 checked against it, a 200 with the leading bytes dropped; https
  only unless built with `loopback=True`).
* `statuses` - `is_success`, `is_server_error`, `is_transient_refusal` (5xx or 408: a token
  request is sent again), the status rules of the transport, Login with Amazon and the document transfer.
* `urls` - `is_https_or_loopback`, `is_http_loopback`; `wire` - boundary models for LWA answers, error bodies, cache entries;
  `clock` - `SystemClock`.

---

### `application`

**Purpose:** what an operation is (`OperationSpec`, `OperationRequest`, `HttpRequest`, `RawResponse`;
the HTTP method is an `http.HTTPMethod` throughout, text refused by `check_http_method` with a
`TypeError` wherever a method is taken, and `IDEMPOTENT_METHODS` decides which are retried after a
server error) and the ports: `OperationTransport`, `HttpSender`, `AccessTokenSource`, `TokenCache`, `Clock`,
`RestrictedTokenSource`, `RestrictedTokenIssuer`, `DocumentTransfer`. `retry.RetryPolicy` is the
pure retry value (counts, equal-jitter backoff) the transport and the document helpers each hold
their own of. An `HttpSender` bounds each
exchange by its own deadline and by the rest of the running call's budget, which reaches it through
`adapters.call_budget.active_budget()` rather than a parameter.

---

### `domain`

**Purpose:** framework-free types: the error family, credentials
(`LwaCredentials`, `LwaGrant`, `AccessToken`, `GrantlessScope`), marketplaces (`Region`,
`Marketplace`, `MARKETPLACES`, `resolve_marketplace`), rate limits (`RateLimitSpec`, `TokenBucket` (an immutable value),
`RatePolicy`, `RatePlan`), the one record of an operation's identity (`OperationKey`: package,
operationId and an optional method, which `OperationSpec.key`, the rate limiter's buckets, the
override keys and the restricted list all use; `parse_operation_key`, and `OVERRIDE_METHODS`, the
methods an override may name, which `parse_operation_key` and `RatePolicy` apply to override keys only)
and the restricted operations (`RESTRICTED_OPERATIONS`, a read-only mapping keyed by `OperationKey`
without a method,
`DataElement`, `restricted_operation`), and `MAX_TIMEOUT_SECONDS` (2147483, the largest timeout on
every platform), which `config` bounds its timeouts with and `adapters.deadline` checks against.

`domain.errors` holds every error a caller catches. Refused before anything is sent:
`ParameterValueError` (a `ValueError`: a path value that is empty, `.` or `..`, a datetime without
a timezone, a NaN or infinite number, a `Decimal` amount a JSON number cannot carry exactly (past
15 significant digits or a double's range), a comma inside a comma-separated query value, a header
value that is not printable ASCII) and its subclass `RequestLimitError` (a
value outside a limit the model declares). The `AmazonApiError` family, raised once a request is
built:

* `AuthenticationError`: Login with Amazon refused the credentials; the SP-API, or the Tokens API
  for a Restricted Data Token, refused a call with 401 or 403 twice, or once with a token fetched
  after an earlier refusal; a token answer gave a lifetime
  not above zero or longer than one day, held no usable token, or a Restricted Data Token that is
  not printable ASCII (these three with status 200).
* `ApiError`: any other SP-API refusal, with Amazon's `errors` list; its subclass `ThrottledError`
  when the retries after a 429 (of the SP-API or of Login with Amazon) ran out.
* `RequestTimeoutError`: no complete answer within one exchange's deadline; its subclass
  `CallTimeoutError` when the next wait, backoff or exchange would overrun `call_timeout`.
* `NetworkError`: the connection failed before an answer arrived, or the answer's
  content-encoding did not decode (its message then says the answer arrived and the request may
  have been carried out); retried like a dropped connection for an idempotent call. An answer
  larger than `MAX_ANSWER_BYTES` is one too, with `transient` False: never sent again.
* `UnexpectedResponseError`: a 2xx answer does not fit the operation's model even when read
  leniently, is not UTF-8 JSON, or holds NaN, Infinity or a number past a double's range (raised
  by `apis._runtime.decode_model`, `decode_adapter`, `decode_exact_model` and
  `decode_exact_adapter`).
* `SandboxOnlyOperationError`: a sandbox-only operation called through a transport for production,
  refused before anything is sent.
* `DocumentError`: a feed or report document, or a notification, could not be moved, decoded or
  read into its model (a storage refusal, damaged compressed content, a document over its limit or
  in a charset the reader cannot read, a row that fails its model).

`domain.errors.problem_line` renders one pydantic problem as `<loc joined with dots>: <msg>`, never
with its input; `apis._runtime`, `schemas._problems` and `config` render refusals with it, and
`SHOWN_PROBLEMS` (3) is how many of them a refusal names. `domain.errors.shown_text` replaces
token- and secret-shaped words with `***`, escapes the control characters of outside text and cuts
it at 500 characters; every message that repeats outside text (Amazon's error text, the Login with
Amazon refusal, a JSON key, a document's charset, compression or member name) passes it through. `domain.errors.TOKENS_OPERATION`
(`createRestrictedDataToken`) is the operation a Tokens API refusal carries; the issuer, the
Restricted Data Token provider and the refusal texts read it.

---

## Implementation Details

**Rate limits:** each generated operation carries a `RateLimitSpec` read from the model's
description, overridden by a table from Amazon's rate-limit pages where they disagree or the model
is silent (sp-api-facts.md section 4). The sandbox uses 5 requests per second, burst 15, for every
operation without an override, and no application-wide bucket.
`[amazon.rate_limit]` adjusts them per process: an override, keyed by `<api>.<operationId>` for every
method of the operationId or by `<api>.<operationId>.<METHOD>` for one method (which wins over the
key without one), replaces that operation's rate and burst, in production and in the sandbox (and the answer header no longer moves it), and raises the
application-wide bucket's rate and burst to its own where they are lower (never lowers them, since
the other selling partners still count against it), `share` then multiplies every rate (the header's too)
and burst (rounded down, at least 1), and `enabled = false` makes `acquire` return at once.

**Retries:** equal-jitter backoff, `min(cap, base * 2**(n-1))` halved plus a random share of the
other half. A timeout is never retried. A backoff or limiter wait that would reach the end of the
call budget is refused before it starts (a wait ending exactly at the budget's end counts as
reaching it); a backoff refused that way raises `CallTimeoutError` from the failure it would have
retried. A lock another thread holds while it fetches a token is not timed; the waiting call checks
its budget again before it sends.

**Restricted Data Tokens:** asked for per method and path template (`/orders/v0/orders/{orderId}`),
so one token serves every order; `getReportDocument` is sent with one only when
`[amazon.restricted_data] report_documents` is true: a token for the concrete document path of each
call (Amazon allows no generic path there), not kept, no data elements. When the Tokens API answers
400 `InvalidInput` "Invalid or unsupported document ID found", that call goes with the access token
and a WARNING is logged. In the sandbox the token is requested from the region's production host.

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
* `tests/test_readme.py` runs every example and command line of the README and the docs pages it
  links against those fakes.
* `tests/test_generated_packages.py` regenerates every package and compares it with the files on
  disk; `tests/test_sandbox_examples.py` round-trips every example in Amazon's models.
* `tests/test_generated_schemas.py` does the same for the schema modules, checks one module and one
  registry row per schema file, and round-trips Amazon's 56 document examples;
  `tests/test_generator_json_schema.py` covers each JSON Schema rule on a small fixture.
* `tests/test_documents.py` measures peak memory of a download, an upload, a JSON report read row by
  row and a listings feed upload at two sizes in a fresh interpreter.
* `tests/test_document_reading.py` reads every report example row by row and whole in pieces of 1,
  7 and 65,536 bytes, covers the scanner's hard cases, the limits and charsets, and checks with
  `cpu_cost.growth_ratio` that the scan stays linear; `tests/test_notifications_and_feeds.py` reads
  every notification example and writes the listings feed example back.
* Doctests run via `--doctest-modules`. Coverage gate: `fail_under = 85`.
* `tests/integration/` (markers `integration` and `local_only`, run by `make testintegration`)
  calls Amazon's hosted sandbox with a sandbox application's credentials
  (docs/integration-tests.md): every static sandbox entry through the generated client
  (`sandbox_cases.py` builds the calls from the generator's own reading of the models and picks each entry's host, `SANDBOX_HOSTS`
  naming the operations the sandbox serves on the EU host only, while the ones served on the NA host
  only reach it by the default rule; `sandbox_known.py` lists the entries the
  sandbox answers differently, as strict `xfail`), the FBA Inventory dynamic sandbox, `health` and
  `catalog-search` through `main()`, and a report download with its storage headers; no sandbox
  test calls a production host. The grantless entries take their token from the production
  application's credentials (`conftest.py`, `grantless_credentials`), since Login with Amazon refuses
  the sandbox application's grantless request, and skip without them. `test_live_production_readonly.py` makes read-only calls against a
  live seller account when `production_credentials.py` finds one (two variables of its own): every
  client sends through `ReadOnlyTransport`, which refuses any operation that is not a GET unless it
  carries `mode=VALIDATION_PREVIEW` (Listings Items put and patch, which Amazon checks without
  saving; those tests need the seller id), and the tests assert field names, never values. `test_production_guards.py` checks the guard and the
  variables without a network.

---

## Known Limitations & Future Enhancements

* The live tests that run with the sandbox application's credentials call the hosted sandbox
  only. Production is reached only by the opt-in tests named above: the grantless entries take
  their token from the production application, and `test_live_production_readonly.py` makes
  read-only calls, Restricted Data Tokens included, against a live seller account when its own two
  variables are set. Nothing runs them in CI.
* The Data Kiosk `*.graphql` files are not read. An EventBridge event is not unwrapped (Amazon shows
  no example of it); the caller passes the notification it carries.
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
