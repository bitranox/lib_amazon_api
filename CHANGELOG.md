# Changelog

All notable changes to this project will be documented in this file following
the [Keep a Changelog](https://keepachangelog.com/) format.

## [Unreleased]

### Added

- Supported platforms: Python 3.11 to 3.15, on Linux and Windows.
- Every enum, generated and hand-written, is a `StrEnum`: `str()`, an f-string and `format()` give
  the value Amazon sends and expects, and the JSON wire form is the value as before.
- Project scaffold from the bitranox library template, and the design plan for a typed Python client of
  the whole Amazon Selling Partner API (`docs/plans/2026-12-10-lib-amazon-api-design.md`).
- Generated clients for all 73 SP-API model files, read from Amazon's models vendored under `spec/` at a
  pinned commit: one package per model file, `lib_amazon_api.apis.<api>_<version>`, holding a client
  class, pydantic models and typed keyword parameters. An operation that pages with a token also gets
  an `iter_<operation>_pages` method; where the model says the token goes alone ("include this
  token as the only parameter"), later pages carry only the token and the required parameters. A
  deprecated operation warns with `DeprecationWarning` pointing at the line that called it; its
  pager warns once, at the first page. Each parameter and model-field docstring names the limits
  the model states (item count, length, range, pattern), including those an alias definition
  brings.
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
  Each generated method's docstring names the exceptions it raises.
- Requests are held to the limits Amazon's models declare, before anything is sent: `minItems` and
  `maxItems` (a comma-separated query list counts its values, not its characters), `minLength` and
  `maxLength` (counted in code points), `minimum`, `maximum` and their exclusive forms, and
  `pattern`, on path, query and header parameters and on every field of a request body, in models
  only requests carry and in models answers carry too. A value outside a limit raises
  `RequestLimitError` (a `ParameterValueError` in `lib_amazon_api.domain.errors`) naming the
  operation, the parameter or `<Model>.<field>`, and the limit, never the value. Patterns run in
  pydantic-core's regex engine (Rust regex): unanchored unless the pattern anchors itself, `$`
  only at the very end, `\d`, `\w` and `\s` matching Unicode, `\p{L}` classes supported. The
  generator refuses a request pattern that engine cannot compile (none of the 24 distinct ones
  does) and limits on a map's values, and leaves out a keyword written on a kind of value it does
  not apply to (`maxLength` on five messaging attachment lists, `pattern` on the vehicles `Year`
  and `Month` numbers), naming each in its report. `uniqueItems` and `multipleOf` are named in
  docstrings only. Answers are never checked against limits: an answer outside them still decodes.
- The `[amazon]` configuration section (credentials, region, marketplaces, seller id, sandbox) with
  `[amazon.token_cache]`, `[amazon.http]` and `[amazon.restricted_data]`, loaded through
  lib_layered_config and overridable from the environment.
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
- A budget for the whole call: `[amazon.http] call_timeout` (seconds, above 0 and at most 2147483,
  default 600) bounds one call of a generated method, its rate-limiter waits, Login with Amazon and
  Tokens API requests, every exchange, retry and backoff included; each page of a pager is one call.
  A wait that would reach the end of the budget raises `CallTimeoutError` (a `RequestTimeoutError`,
  in `lib_amazon_api.domain.errors`) at once, without sleeping; a backoff cut that way raises it
  from the failure it would have retried. Each exchange gets `min(request_timeout, what is left)`.
  Feed and report document transfers are not counted.
- Restricted Data Tokens: an operation that returns personal data is sent with a token from the
  Tokens API, asked for once per operation path and kept until shortly before it expires.
  `[amazon.restricted_data]` switches this off or names the data elements to ask for;
  `report_documents = true` sends Reports `getReportDocument` with a token too, for reports that
  hold personal data. With
  `sandbox = true` the token comes from the production Tokens API, as a sandbox call needs. A
  token request for one operation never holds up a call to another. A token the Tokens API refuses
  raises an `AuthenticationError` naming the resource and the `[amazon.restricted_data]` setting
  that sends such calls without one. `lib_amazon_api.domain.RESTRICTED_OPERATIONS` is a read-only
  mapping keyed by `OperationKey(api, operation_id)`.
- Feed and report documents (`lib_amazon_api.documents`): `FeedDocuments` uploads a file, bytes or an
  iterable of bytes to the presigned URL and reads the processing report; `ReportDocuments` downloads a
  report. Content streams in pieces, GZIP is decompressed on the way, and `save` replaces the target
  file only when the document is complete. On POSIX the saved file is mode 0600 (owner only), also
  when it replaces a file that had another mode; on Windows it takes its folder's access list.
  GZIP is decompressed in windows of 64 KiB, so one large piece takes time in proportion to its
  size. Content declared GZIP that is empty or cut short is a `DocumentError`, and `save` writes
  no file for it.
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
  `lib_amazon_api.cli.sp_api` and no longer in `lib_amazon_api.cli.__all__`. That module is
  imported only when an SP-API command runs or shows its own help, so `--version`, `--help` and
  `info` load none of the SP-API code (the generated clients, the transport, the configuration).
  `CliEnvironment.settings` and `CliEnvironment.transports` default to None, which means the
  layered configuration and Amazon's hosts.
- Integration tests against Amazon's hosted SP-API sandbox (`tests/integration/`, markers
  `integration` and `local_only`, run by `make testintegration`, never by `make test` or CI). They
  read a sandbox application's credentials from the key=value file that
  `LIB_AMAZON_API_TEST_CREDENTIALS_FILE` names, or from `LIB_AMAZON_API___AMAZON__CLIENT_ID`,
  `_CLIENT_SECRET` and `_REFRESH_TOKEN`, and skip without them; README "Integration tests" gives the
  file format. Every static sandbox entry of every model is sent through the generated client to the
  sandbox host of its marketplace's region and its answer compared with the model's; entries the
  sandbox answers differently are strict `xfail` with the reason in
  `tests/integration/sandbox_known.py`. The FBA Inventory dynamic sandbox runs end to end, `health
  --json` and `catalog-search` run through `main()`, and a report downloads through the library. No
  production host is called: Restricted Data Tokens are off and the production endpoint points at an
  unreachable local port, so the Restricted Data Token tests skip.
