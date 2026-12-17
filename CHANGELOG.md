# Changelog

All notable changes to this project will be documented in this file following
the [Keep a Changelog](https://keepachangelog.com/) format.

## [Unreleased]

### Changed

- Runtime floor raised: `filelock>=4.4.2`.

## [2.0.0] - 2026-12-14

This release changes the public API in many places (marked **Breaking**); the library had no
outside users yet, so no old name is kept beside its replacement.

### Added

- `MAX_ANSWER_BYTES` (32 MiB): the most of one SP-API or Login with Amazon answer the sender reads.
  An answer over it is a `NetworkError` with `transient` False (`NetworkError.oversized_answer`),
  named in its message, and is never sent again.
- `MAX_OBSERVED_RATE` (1000 per second): the largest rate an `x-amzn-RateLimit-Limit` header may state.
- `apis._runtime.AmazonDecimal`, `decode_exact_model`, `decode_exact_adapter`, `FiniteJsonValue` and
  `worded_for_json`.
- `domain.errors.shown_text`, `problem_line`, `SHOWN_PROBLEMS`, `LimitKeyword` and `TOKENS_OPERATION`,
  re-exported by `lib_amazon_api.domain` together with `OperationKey`, `parse_operation_key`,
  `OVERRIDE_METHODS`, `check_http_method` and `check_override_method`.
- `lib_amazon_api.apis.api_names()`, `lib_amazon_api.restricted_token_issuer` and
  `lib_amazon_api.application.retry` (the new homes of moved names, see Changed).
- An import-linter `forbidden` contract keeps pydantic, httpx2, filelock, lib_layered_config,
  lib_log_rich, rich_click, click, rich and lib_cli_exit_tools out of `domain` and `application`.

### Changed

- **Breaking:** Amazon's decimal amounts (the `BigDecimal`, `BigDecimalType` and `Decimal` number
  definitions of finances, finance remittance, transfers, seller wallet, fulfillment inbound v0 and
  external fulfillment shipments) are `decimal.Decimal`, read without rounding and written as JSON
  numbers. An amount a JSON number cannot carry exactly (more than 15 significant digits, or past a
  double's range) is refused when a request is checked or a model is dumped to JSON, naming the
  field, instead of being rounded; `model_dump()` keeps it whole. Other number fields stay as
  Amazon's models type them (docs/calling-an-api.md lists which).
- **Breaking:** `OverrideKey` / `parse_override_key` are replaced by `OperationKey` /
  `parse_operation_key`, one record for an operation's identity (api, operationId, method).
  `OperationSpec.key` returns one; `RatePolicy.override_for` and `restricted_operation` take one;
  `RestrictedOperation` has `key` instead of `api` and `operation_id`.
- **Breaking:** the HTTP method is an `http.HTTPMethod` in `OperationSpec`, `HttpRequest`,
  `RestrictedResource` and `OperationKey`; a method given as text is refused with a TypeError. Only
  a rate-limit override is limited to GET, PUT, POST, DELETE and PATCH.
- **Breaking:** `RateOverride` is renamed `RatePlan`; `RatePolicy.scaled(plan)` takes and returns one.
- **Breaking:** `RequestLimitError` carries `keyword` (a `LimitKeyword`) and `bound` instead of `limit`.
- **Breaking:** `AmazonSettings.marketplace_ids` holds the stores resolved to `Marketplace` values
  when the settings load (a dump writes their ids); `AmazonSettings.marketplaces()` is removed.
  `client_id`, `client_secret`, `seller_id` and `application` are None when unset (a blank value
  reads as None), as `refresh_token` and `region` already were.
- **Breaking:** public functions and methods take every parameter after the first by keyword, for
  example `ReportDocuments.save(id, *, target)`, `FeedDocuments.save_result(id, *, target)`,
  `upload_listings_feed(header, *, messages)`, `iter_rows` / `parse_document(chunks, *, model)`,
  `notification_model(type, *, payload_version)`, `marketplace_ids(settings, *, given)`, the
  `RequestBuilder` methods, `decode_model` / `decode_adapter(..., *, response)`, `TokenCache.set` and
  the `RateLimiter` methods.
- **Breaking:** moved names: `TokensApiIssuer` to `lib_amazon_api.restricted_token_issuer` (no longer
  in `composition`), `commands.api_names` to `lib_amazon_api.apis.api_names`, `RetryPolicy` to
  `lib_amazon_api.application.retry`.
- **Breaking:** ports and value types: `AccessTokenSource.invalidate` is split into
  `can_renew(refused) -> bool` and `invalidate(refused) -> None`; `RestrictedTokenSource.invalidate`
  takes `refused=` and drops only that token; `TokenCache.set` takes `stale=` and drops the other
  entries it names; `TokenBucket` is an immutable value; `CallBudget.ensure_left` returns the
  seconds left; `create_document_transfer` takes `overrides=` and `HttpxDocumentTransfer` takes
  `loopback=`.
- **Breaking:** `report_model(..., audience=)` takes an `Audience` only; text is refused with a TypeError.
- `[amazon.http]` and `[amazon.documents]` `backoff_base` above `backoff_cap` is refused when the
  settings load; `create_transport` and `create_document_policy` no longer check it.
- `shown_text` escapes control characters in Amazon's text, cuts it at 500 characters and replaces
  words shaped like a token or a client secret with `***`; every error message that repeats outside
  text uses it.
- The HttpSender port states that a sender honours the running call's budget.
- `parse_document` holds less memory (about 17% less on a 31 MB report, not faster) for a document
  that contains neither NaN nor Infinity; `iter_rows` reads rows about 40% faster.
- The client generator names drifted files with `/` on Windows too.

### Fixed

- A Decimal with a huge exponent, in an answer or a request, is refused at once instead of making a
  dump or a request check take time and memory that grow with the exponent.
- `decode_exact_*` refuse what `decode_model` refuses (byte order mark, UTF-16, a lone surrogate, a
  number past a double's range), with the same messages; an undeclared member dumps the same
  whichever decoder read it.
- NaN, Infinity and an overflowing literal such as `1e400` in an undeclared member or a free-form
  field are refused by every JSON reader of answers, documents and notifications.
- A document refusal is worded the same read whole and row by row.
- An answer over 32 MiB is refused, and a timed-out exchange stops reading.
- A presigned document URL must be https unless the SP-API endpoint override is an http loopback URL.
- A token that is not printable ASCII is refused where it enters, or reads as a cache miss.
- A late refusal no longer drops a Restricted Data Token that has already been replaced.
- A failed token request gives its rate-limiter token back.
- The wait for the token cache lock is bounded by the call budget, the token cache folder is
  owner-only on first use, and the cache file drops expired and damaged entries of other grants
  when it is rewritten. A relative `XDG_CACHE_HOME` or `LOCALAPPDATA` is ignored for its default path.
- A rate header that is not a plain decimal, or states more than 1000 per second, is ignored; the
  limiter drops buckets a new one would equal once many are held.
- A resumed download whose Content-Range start is absurdly long is refused as another range.
- An upload answered 403 raises a DocumentError naming the feed document and saying to call
  `upload()` again.
- `iter_*_pages` stops when an answer names a page token it already sent, so a cycle of tokens ends.
- `resolve_marketplace` matches a code in ASCII only and an id exactly.
- The Restricted Data Token refusal no longer claims a default; an `[amazon.rate_limit]` override
  that names no operation is refused with an example of both key forms.
- The generator's snake_case no longer takes quadratic time on a long run of capitals.

## [1.0.0] - 2026-12-14

### Added

- Read-only integration tests against a live seller account
  (`tests/integration/test_live_production_readonly.py`), run by `make testintegration` only when
  `LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE` and `LIB_AMAZON_API_TEST_PRODUCTION_REGION` are
  set. A guard refuses every operation that is not a GET before it is sent, except a Listings
  Items submission in Amazon's validation-only mode, and the tests assert field names, never
  values: marketplace participations, Orders v0 with and without a Restricted Data Token, Orders
  2026-01-01 searchOrders, the report-document token fallback, a settlement report download, a
  Range request to its storage, and, with `LIB_AMAZON_API_TEST_PRODUCTION_SELLER_ID` set, a stock
  of 0 for an own listing and a new offer with a stock of 0, both validated and not saved.
- The five Non-Amazon marketplaces (ids Amazon gives sales outside its storefronts) are in the
  marketplace table as `DE-NONAMAZON`, `FR-NONAMAZON`, `IT-NONAMAZON`, `ES-NONAMAZON` and
  `UK-NONAMAZON`, so `[amazon] marketplace_ids` and `--marketplace` accept them by code or id.
  Their ids were seen on one seller account; whether every seller has the same ids is unverified.
- The 18 grantless sandbox entries (Notifications, Tracking) take their token from the production
  application's credentials when `LIB_AMAZON_API_TEST_PRODUCTION_CREDENTIALS_FILE` is set, and skip
  without it: Login with Amazon refuses the sandbox application's grantless request. The 13 Tracking
  entries now pass; the 5 Notifications entries stay strict xfails with the sandbox's real answers.
- docs/finding-your-seller-id.md: the seller id is not the account identifier Seller
  Central's account details page shows, and a short script finds it from the offers on the ASINs of
  recent orders, confirmed by Listings Items.
- A rate-limit override can name one HTTP method of an operationId:
  `[amazon.rate_limit.overrides] "shipping_v2.linkCarrierAccount.POST" = { rate = 10, burst = 10 }`
  raises the POST and leaves the PUT of that operationId (80 requests per second, burst 100) at its
  own rate. The key without a method still applies to every method; the key with one wins over it.
  The method is GET, PUT, POST, DELETE or PATCH in upper case; any other word, and a method the
  operation does not have, is refused with a `ConfigurationError` naming the key. `OverrideKey`
  holds such a key, `parse_override_key` reads one from its text, and `OVERRIDE_METHODS` lists the
  methods it may name.

### Changed

- `RatePolicy.overrides` holds `OverrideKey` records instead of `<api>.<operationId>` text, and
  `RatePolicy.override_for` needs `method=`. This breaks code that builds a `RatePolicy` by hand or
  calls `override_for` without the method; build each key with `parse_override_key`. A key that
  can never match is refused instead of being ignored: a text key raises `TypeError` naming what
  to pass, and an `OverrideKey` with an empty api or operation id, or with a method other than
  GET, PUT, POST, DELETE or PATCH in upper case, raises `ValueError`. A repeated key is refused
  naming the key; one key without a method and one naming a method of the same operation are two
  keys and may stand together.
- The README is short: why the library exists, its features, installation, the quick start and
  the architecture, with a table linking one page per topic under `docs/` (configuration, finding
  the seller id, calling an API, request validation, Restricted Data Tokens, feed and report
  documents, document models, command line, integration tests). The topic text moved there
  unchanged; `tests/test_readme.py` still runs every example on those pages.
- The README's links to files of the repository are absolute GitHub URLs, so they work on the PyPI
  project page, where a relative link is a 404. The status line names no version, and the package
  declares `Development Status :: 5 - Production/Stable`.
- The `--json` envelope is ASCII: every other character is a `\uXXXX` escape. It stays parseable
  through any stdout encoding, and a C1 control or a right-to-left override from Amazon's answer
  no longer reaches the terminal raw (the human output already replaced them).

### Fixed

- A report or feed document whose storage answer names an escape-decoding or shift-state charset
  (`raw_unicode_escape`, `unicode_escape`, `ISO-2022-JP`) is refused with `DocumentError`: such a
  charset turned an escaped quote inside one string into a real one, so the rest of the value was
  read as other fields of the row. A charset naming a codec that is no text codec (`base64`,
  `rot13`, `zlib`, `idna` and the like) now raises `DocumentError` too, not a bare `LookupError` or
  `UnicodeError`. The single-byte charsets accepted are an explicit list (ISO-8859-x, windows-125x,
  the DOS code pages, KOI8, the Mac code pages and a few more), and the refusal names them.
- An SP-API, Login with Amazon or storage answer whose `content-encoding` does not decode (a
  `gzip` label on a body that is no gzip) raises `NetworkError` instead of a bare
  `httpx2.DecodingError`, which no `except AmazonApiError` caught. Like a connection dropped
  mid-read, it is retried for an idempotent call and for the token request. Its message says that
  an answer arrived and the request may have been carried out
  (`createThing got an answer that could not be read (DecodingError); ...`), so a caller does not
  read a POST that may have been processed as one that never arrived.
- A refused access token is no longer handed out again when the token cache could not delete it
  (an unwritable cache folder, a full disk, a lock timeout): until a new token is in hand, a cache
  entry holding the refused token is passed over and a new one is fetched. Before, every call
  was sent twice with the refused token and failed until that token expired, in every process
  sharing the cache.
- A token cache file that cannot be written is logged once per process and file at WARNING
  (naming the file and the error class, never a token); it was only logged at DEBUG, so a cache
  that never shared anything went unnoticed.
- The command line no longer fails with `UnicodeEncodeError` when stdout or stderr cannot encode a
  character, as on Windows with Python 3.11 to 3.14 when the output is redirected or piped (the
  ANSI code page, cp1252 say): an item name in Japanese or a non-ASCII argument echoed in a usage
  error is written as a backslash escape (`\u65e5`) instead, and the command keeps its exit code.

## [0.1.1] - 2026-12-14

### Added

- Free-threaded Python 3.14t and 3.15t are tested in CI on Linux and Windows and declared with the
  `Free Threading :: 2 - Beta` classifier. Every dependency installs from a free-threaded wheel or is
  pure Python, and importing the package leaves the GIL off.

## [0.1.0] - 2026-12-13

### Added

- Typed models of Amazon's report, notification and feed documents, generated from the JSON Schema
  files under `spec/schemas/`: `lib_amazon_api.schemas.{reports,notifications,feeds}.<module>`, one
  module per file, and a registry keyed by report type, notification type plus payload version, and
  feed type. Report and notification models parse like API answers (unknown fields kept, enums
  open, every field optional); the listings feed and its message are strict request models, the
  message a union discriminated on `operationType`. `scripts/generate_schemas.py --check` reports
  drift.
- Reading and writing those documents (`lib_amazon_api.schemas`): `iter_rows(chunks, model)` hands
  a JSON report out row by row with flat memory, `parse_document(chunks, model)` reads it whole up to
  a byte limit, and `report_model(report_type, audience=None)` finds its root model;
  `ReportContent.parse` and `ReportContent.rows` do the same for a download. Two settings bound them:
  `[amazon.documents] max_document_bytes` (32 MiB) and `max_row_bytes` (1 MiB). UTF-8 and
  single-byte charsets that keep ASCII are read; other charsets raise `DocumentError`.
- `parse_notification(body)` reads an SQS notification in either envelope spelling into its model,
  or into the typed `NotificationEnvelope` with the payload as JSON values when no model fits.
  `FEED_PROCESSING_FINISHED` and `REPORT_PROCESSING_FINISHED` at payload version `1.0` (the version
  Amazon's documentation names) read into the same model as at `2020-09-04` (the version their
  schema files name); a registry row lists such versions in `extra_payload_versions`.
- `listings_feed_json(header, messages)` writes a `JSON_LISTINGS_FEED` piece by piece after checking
  each message against its model and limits; `FeedDocuments.upload_listings_feed` uploads it.
- `lib_amazon_api.apis._runtime.check_request_body(value, operation=...)` checks one body against the
  limits its models state, the same check an operation runs when it builds its request.
- Supported platforms: Python 3.11 to 3.15, on Linux and Windows.
- Every enum, generated and hand-written, is a `StrEnum`: `str()`, an f-string and `format()` give
  the value Amazon sends and expects, and the JSON wire form is the value.
- Project scaffold from the bitranox library template.
- Generated clients for all 73 SP-API model files, read from Amazon's models vendored under `spec/` at a
  pinned commit: one package per model file, `lib_amazon_api.apis.<api>_<version>`, holding a client
  class, pydantic models and typed keyword parameters. An operation that pages with a token also gets
  an `iter_<operation>_pages` method; where the model says the token goes alone ("include this
  token as the only parameter"), later pages carry only the token and the required parameters. A
  deprecated operation warns with `DeprecationWarning` pointing at the line that called it; its
  pager warns once, at the first page. Each parameter and model-field docstring names the limits
  the model states (item count, length, range, pattern), including those an alias definition
  brings. The method of an operation in Amazon's list of restricted operations says in its
  docstring how its Restricted Data Token is sent.
  `scripts/generate_apis.py --check` reports any generated file that differs from the models.
- Client class names: the API name (`SellersClient`); when more than one version of an API is
  generated, every version carries its own (`OrdersV0Client`, `Orders20260101Client`).
- Response models accept an answer that leaves out a field the model marks required (the field is
  `None`), a field the model does not declare, and an enum value added after the model was
  generated; request models refuse all three. A request body that carries a model answers carry too
  is refused with a `TypeError` naming `<Model>.<field>` when it leaves out a field the model
  requires, adds a field the model does not declare (unless the model allows undeclared fields), or
  holds a value its enum does not have.
- Date-time fields of response models (`lib_amazon_api.apis._runtime.AmazonDatetime`) read ISO 8601
  and also the `Mon Oct 28 18:49:32 UTC 2019` form some of Amazon's answers use (productFeesV0
  `TimeOfFeesEstimation`), as an aware UTC `datetime`, whatever the machine's locale; a dump writes
  ISO 8601. The day may be two digits or one digit after one or two spaces. In that form a weekday
  that contradicts the date, a day or time that does not exist, a zone word other than `UTC`, and
  surrounding whitespace fail the answer, as does any other text that names no time (such as the
  impossible `2024-02-30`). Request models and parameters still take and send ISO 8601 only.
- Input refused before sending is not an `AmazonApiError`: a `TypeError` for an unknown or missing
  parameter and for such a request body, a `ValueError` for a value that cannot be sent (pydantic's
  `ValidationError` when a request-only model is built, `ParameterValueError` from
  `lib_amazon_api.domain.errors` for a path value that is empty, `.` or `..` and for a datetime
  without a timezone, and for a value of a comma-separated query parameter that holds a comma).
  Each generated method's docstring names the exceptions it raises. A 2xx answer that does not fit
  its model even when read leniently raises `UnexpectedResponseError` (an `AmazonApiError` in
  `lib_amazon_api.domain.errors`, naming each field and reason, never the value).
- Requests are held to the limits Amazon's models declare, before anything is sent: `minItems` and
  `maxItems` (a comma-separated query list counts its values, not its characters), `uniqueItems`
  (items compared as JSON values: `1` equals `1.0`, `True` does not equal `1`, a model or dict by its
  JSON form with object keys in any order; the message names the repeated item's index and the
  earlier one's), `minLength` and `maxLength` (counted in code points), `minimum`, `maximum` and
  their exclusive forms, `multipleOf` (compared as written in decimal), and `pattern`, on path, query and header parameters and on every field of a request body, in models
  only requests carry and in models answers carry too. A value outside a limit raises
  `RequestLimitError` (a `ParameterValueError` in `lib_amazon_api.domain.errors`) naming the
  operation, the parameter or `<Model>.<field>`, and the limit, never the value. Patterns run in
  pydantic-core's regex engine (Rust regex): unanchored unless the pattern anchors itself, `$`
  only at the very end, `\d`, `\w` and `\s` matching Unicode, `\p{L}` classes supported. The
  generator refuses a request pattern that engine cannot compile (none of the 19 distinct
  patterns requests are checked against does), limits on a map's values and a list with both `minItems`/`maxItems` and
  `minLength`/`maxLength`. It reads `minLength` and `maxLength` on a list as its item counts (the
  messaging attachment lists of `sendInvoice`, `confirmCustomizationDetails`,
  `createLegalDisclosure`, `CreateWarranty` and `createDigitalAccessKey` take at most 5
  attachments, and those of `sendInvoice` and `CreateWarranty` at least 1 when a list is given;
  the list stays optional), and the refusal names the keyword the model writes (`must hold at
  most 5 items (maxLength 5 in the model)`). It leaves out any other keyword written on a kind of
  value it does not apply to (`pattern` on the vehicles `Year` and `Month` numbers). Its report
  names each length read as a count and each keyword left out. Answers are never checked against limits: an
  answer outside them still decodes.
- The `[amazon]` configuration section (credentials, region, marketplaces, seller id, sandbox) with
  `[amazon.token_cache]`, `[amazon.http]`, `[amazon.documents]` and `[amazon.restricted_data]`,
  loaded through lib_layered_config and overridable from the environment.
- The SP-API transport (`lib_amazon_api.composition.create_transport`): Login with Amazon access
  tokens for a refresh token or a grantless scope, kept in a file cache several processes share;
  client-side rate limits per caller and operation, from the models plus Amazon's rate-limit pages;
  retries of a 429, and of a 5xx or a connection that failed before an answer arrived for an
  idempotent method, with jittered exponential backoff; a hard
  deadline per exchange; typed errors (`AuthenticationError`, `ApiError`, `ThrottledError`,
  `RequestTimeoutError`, `NetworkError`, `SandboxOnlyOperationError`); the sandbox hosts.
  An answer's `x-amzn-RateLimit-Limit` header moves the operation's bucket to the rate it states,
  but never below 0.0056 requests per second (`MIN_OBSERVED_RATE` in
  `lib_amazon_api.adapters.rate_limiter`, the lowest rate Amazon documents): a lower header is
  clamped to it and logged as a warning once per operation, so one broken header cannot make
  later calls wait for hours.
  `close()` (or a `with` block) releases its connections. A token request that fails before the
  call is sent (a failed connection, a 5xx or 408, a Login with Amazon 429) is retried with the
  same backoff and budget for every method; a Login with Amazon 429 beyond that budget is a
  `ThrottledError`. `AuthenticationError.operation` names the refused operation.
  A call the SP-API refuses twice (401 or 403, the second time with a fresh token) raises an
  `AuthenticationError` whose message names the possible causes without picking one (a role the
  application lacks, an API not served on the region's host, a grantless operation called with a
  seller's refresh token: Amazon answers 403 "Access to requested resource is denied." for each)
  and ends with Amazon's first error code and message. In every exception message, a word of
  Amazon's error text shaped like an access, refresh or Restricted Data Token or a client secret
  is replaced with `***`.
- A budget for the whole call: `[amazon.http] call_timeout` (seconds, above 0 and at most 2147483,
  default 600) bounds one call of a generated method, its rate-limiter waits, Login with Amazon and
  Tokens API requests, every exchange, retry and backoff included; each page of a pager is one call.
  A wait that would reach the end of the budget raises `CallTimeoutError` (a `RequestTimeoutError`,
  in `lib_amazon_api.domain.errors`) at once, without sleeping; a backoff cut that way raises it
  from the failure it would have retried. Each exchange gets the smaller of its own timeout
  (`request_timeout`, or `lwa_timeout` for a Login with Amazon request) and what is left.
  Feed and report document transfers are not counted.
- Restricted Data Tokens: an operation that returns personal data is sent with a token from the
  Tokens API, asked for once per operation path and kept until shortly before it expires.
  `[amazon.restricted_data]` switches this off or names the data elements to ask for;
  `report_documents = true` sends Reports `getReportDocument` with a token too, for reports that
  hold personal data; that token is asked for the concrete document path of each call (Amazon allows
  no generic path for this operation) and is not kept. When the Tokens API answers it with 400
  `InvalidInput` "Invalid or unsupported document ID found" (case, runs of whitespace and a trailing
  period ignored), the call is sent with the access token and a WARNING is logged on
  `lib_amazon_api.adapters.restricted_tokens`, naming the operation and the document path; every
  other refusal still raises. With
  `sandbox = true` the token comes from the production Tokens API, as a sandbox call needs. A
  token request for one operation never holds up a call to another. A token the Tokens API refuses
  raises an error that names the operation called, what its token was asked for, the possible
  causes, the `[amazon.restricted_data]` settings that send such calls without one, and ends with
  Amazon's first error code and message (token-shaped words hidden): an `AuthenticationError` for
  401 or 403 twice (cause named: the application holds none of the roles the Tokens API requires),
  an `ApiError` for 400 (causes named, as measured against production: a missing role for the data
  elements asked for, and a path the Tokens API issues no token for, answered for the document of a
  report that holds no personal data). `status`, `errors` and `operation`
  (`createRestrictedDataToken`) stay the Tokens API's. `lib_amazon_api.domain.RESTRICTED_OPERATIONS` is a read-only
  mapping keyed by `OperationKey(api, operation_id)`.
- Feed and report documents (`lib_amazon_api.documents`): `FeedDocuments` uploads a file, bytes or an
  iterable of bytes to the presigned URL and reads the processing report; `ReportDocuments` downloads a
  report. Content streams in pieces, GZIP is decompressed on the way, and `save` replaces the target
  file only when the document is complete. On POSIX the saved file is mode 0600 (owner only), also
  when it replaces a file that had another mode; on Windows it takes its folder's access list.
  GZIP is decompressed in windows of 64 KiB, so one large piece takes time in proportion to its
  size. Content declared GZIP that is empty or cut short is a `DocumentError`, and `save` writes
  no file for it. `ReportDocuments.download` starts a report download and returns a `ReportContent`
  that names the storage service's `content_type` and its `charset` parameter (`None` when absent;
  quotes removed, the name matched in any case, the value as written) before any content is read,
  and can be iterated or saved; the content is never decoded to text. `charset_of` reads that
  parameter from a header. `DocumentTransfer.download` takes an optional `on_content_type` callback
  for it.
- Feed and report document transfers are retried after HTTP 500, 502, 503 or 504 from the storage
  service, a dropped connection or a socket timeout, as the `[amazon.documents]` section says
  (`max_retries = 4` for the whole transfer, `backoff_base = 1.0`, `backoff_cap = 30.0`, the same
  ranges and the same equal-jitter backoff as `[amazon.http]`; `backoff_base` above `backoff_cap`
  is a `ConfigurationError`). A download (`save`, `chunks`, iterating a `ReportContent`,
  `save_result`, `result_chunks`) continues from the next byte with `Range: bytes=<n>-`: a 206
  starting there is read on, a 200 is read again with the first `n` bytes dropped, a 206 starting
  elsewhere is a `DocumentError`; GZIP decompression keeps its state across the break. A URL
  younger than 4 minutes (`URL_REUSE_SECONDS`; Amazon's URLs expire after 5) is used again, an
  older one is replaced through `getReportDocument` or `getFeedDocument`; a 403 gets one fresh URL
  at once, a second 403 is raised. `FeedDocuments.upload` sends a file, bytes or a spooled iterable
  again whole, to the same URL, only while it is younger than 4 minutes, and never creates a second
  feed document; then, when no retry is left, or for an iterable given with `size` (read once), it
  raises a `DocumentError` naming the feed document, so the caller can call `upload()` again. An
  iterable without `size` is spooled before `createFeedDocument`. `DocumentTransfer.download`
  takes a keyword `start=0` (the helpers pass it only when continuing), and
  `create_document_policy` an optional `overrides` (its clock and jitter).
- Command line: `health` (getMarketplaceParticipations), `call <api> <operation> --param name=value`
  for any generated operation, `asin-for-sku <sku>` and `catalog-search --identifier <ean>` (both
  ask each marketplace in its own call, as the operations take one at a time). Each
  takes `--json` for one envelope `{ok, command, data, skipped}` on stdout; errors and warnings go to
  stderr; exit code 0 yes, 1 no, 2 error. Under `--json` a usage error is an envelope as well
  (exit 2). Text from Amazon (item names, store names, error messages) is printed with its
  non-printable characters replaced. A marketplace of another region than `[amazon] region` is
  refused, in the configuration and as `-m`. `catalog-search` reads every page and sends
  `[amazon] seller_id` for a SKU search, refusing one without it. `call` reads a number only as
  JSON writes one (`10`, `2.5`), and for an operation id the model gives two HTTP methods it asks
  for one of the two method names. `info` prints the package metadata; these five are the only
  commands, and the package root `lib_amazon_api` exports only `print_info`.
- `lib_amazon_api.cli` is a package: its root module holds the root group, `info`, `main`,
  `CliEnvironment`, `CliContext`, the exit codes and `CLICK_CONTEXT_SETTINGS`; the SP-API commands
  `cli_health`, `cli_call`, `cli_asin_for_sku` and `cli_catalog_search` are in
  `lib_amazon_api.cli.sp_api` and not in `lib_amazon_api.cli.__all__`. That module is
  imported only when an SP-API command runs or shows its own help, so `--version`, `--help` and
  `info` load none of the SP-API code (the generated clients, the transport, the configuration).
  `CliEnvironment.settings` and `CliEnvironment.transports` default to None, which means the
  layered configuration and Amazon's hosts.
- Integration tests against Amazon's hosted SP-API sandbox (`tests/integration/`, markers
  `integration` and `local_only`, run by `make testintegration`, never by `make test` or CI). They
  read a sandbox application's credentials from the key=value file that
  `LIB_AMAZON_API_TEST_CREDENTIALS_FILE` names, or from `LIB_AMAZON_API___AMAZON__CLIENT_ID`,
  `_CLIENT_SECRET` and `_REFRESH_TOKEN`, and skip without them; README "Integration tests" gives the
  file format. Every static sandbox entry of every model is sent through the generated client and
  its answer compared with the model's: to the one sandbox host that serves its operation where the
  sandbox serves it on one host only (measured), else to the sandbox host of the region of the
  marketplace it names, else to the NA host; entries the sandbox answers differently are strict `xfail` with the reason in
  `tests/integration/sandbox_known.py`. The FBA Inventory dynamic sandbox runs end to end, `health
  --json` and `catalog-search` run through `main()`, and a report downloads through the library. No
  production host is called: Restricted Data Tokens are off and the production endpoint points at an
  unreachable local port, so the Restricted Data Token tests skip.
- A float that is NaN or infinite is refused everywhere it would travel: a model field (request or
  response models refuse it when built or decoded), a free-form value anywhere in a request body
  (`ParameterValueError` naming where, before anything is sent; JSON has no such number and it would
  have gone out as `null`), a path, query or header parameter (`ParameterValueError`), and the
  `NaN`/`Infinity` literals in a report document or notification (`DocumentError`).
- A header parameter value (an idempotency key, `Accept-Language`) and the `content_type` of
  `FeedDocuments.upload` must be printable ASCII: a line break, control character or non-ASCII
  letter raises `ParameterValueError` before anything is sent, instead of a connection failure
  that was retried or a bare `UnicodeEncodeError`.
- `create_transport` without a refresh token (and without a grantless scope) raises
  `ConfigurationError` naming `[amazon] refresh_token`, so the command line answers with its error
  envelope and exit 2 instead of a traceback.
- `[amazon.token_cache] path` must be absolute; a leading `~` is expanded. A relative path is
  refused when the settings load: each working directory would have got its own cache file.
- A 401 or 403 renews the access token at most once per token: the token fetched in place of a
  refused one is marked `renewed` (in the shared cache too), and a later refusal of it raises
  `AuthenticationError` at once instead of fetching a new token on every call. The shared cache
  entry is removed only while it still holds the refused token, so a newer token another process
  stored stays. A refused Restricted Data Token renews that token only, not the access token.
- A datetime without a timezone anywhere in a request body (a request model, a model answers and
  requests share, a free-form value) raises `ParameterValueError` naming the field before anything
  is sent, as it already did for a path, query or header parameter: it would have gone out without
  an offset, and Amazon would have read it in a zone of its own.
- `FeedDocuments` and `ReportDocuments` take the `[amazon.documents]` retries and parse limits as
  `policy=` (a `DocumentPolicy`, built by `create_document_policy(settings)`), apart from the
  transfer that `create_document_transfer(settings)` builds: a `DocumentTransfer` of the caller's
  own, or a wrapper around the library's, keeps the configured values.
- `[amazon.rate_limit]` sets the client-side rate limiter: `enabled` (default true; false sends at
  once and leaves the pace to Amazon's 429 answers and the retries), `share` (default 1.0, above 0
  and at most 1: the fraction of every rate and burst this process uses, `1/N` for N processes
  calling for one seller) and `overrides` (rate, above 0 and at most 1000 requests per second, and
  burst, 1 to 1000, keyed by `<api>.<operationId>`, for a usage plan above the documented one, in
  production and against the sandbox; it also raises the operation's application-wide rate and
  burst, where Amazon names one, to its own where they are lower, so one seller can use the whole
  override; a key that names no operation stops `create_transport` with a `ConfigurationError`). The domain types
  are `RatePolicy` and `RateOverride`; `RateLimiter` and `shared_rate_limiter` take a `policy`.
- `[amazon.documents] socket_timeout` (seconds, default 30.0, above 0 and at most 2147483) bounds
  each socket operation of a feed or report document transfer, apart from `[amazon.http]
  request_timeout`, which bounds one SP-API exchange: a slow storage link can get a longer stall
  tolerance without lengthening every SP-API deadline.
- `[amazon.token_cache] refresh_margin` is documented as the renewal margin of Restricted Data
  Tokens too (they are kept in the process, never in the cache file), which it already was.
