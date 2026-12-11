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
  deprecated operation warns with `DeprecationWarning`.
  `scripts/generate_apis.py --check` reports any generated file that differs from the models.
- Client class names: the API name (`SellersClient`); when more than one version of an API is
  generated, every version carries its own (`OrdersV0Client`, `Orders20260101Client`).
- Response models accept an answer that leaves out a field the model marks required (the field is
  `None`), a field the model does not declare, and an enum value added after the model was
  generated; request models refuse all three. A request body that carries a model answers carry too
  is refused with a `TypeError` naming `<Model>.<field>` when it leaves out a field the model
  requires, adds a field the model does not declare (unless the model allows undeclared fields), or
  holds a value its enum does not have.
- Input refused before sending is not an `AmazonApiError`: a `TypeError` for an unknown or missing
  parameter and for such a request body, a `ValueError` for a value that cannot be sent (pydantic's
  `ValidationError` when a request-only model is built, `ParameterValueError` from
  `lib_amazon_api.domain.errors` for a path value that is empty, `.` or `..` and for a datetime
  without a timezone). Each generated method's docstring names the exceptions it raises.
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
  `close()` (or a `with` block) releases its connections.
- Restricted Data Tokens: an operation that returns personal data is sent with a token from the
  Tokens API, asked for once per operation path and kept until shortly before it expires.
  `[amazon.restricted_data]` switches this off or names the data elements to ask for;
  `report_documents = true` sends Reports `getReportDocument` with a token too, for reports that
  hold personal data. With
  `sandbox = true` the token comes from the production Tokens API, as a sandbox call needs.
- Feed and report documents (`lib_amazon_api.documents`): `FeedDocuments` uploads a file, bytes or an
  iterable of bytes to the presigned URL and reads the processing report; `ReportDocuments` downloads a
  report. Content streams in pieces, GZIP is decompressed on the way, and `save` replaces the target
  file only when the document is complete. On POSIX the saved file is mode 0600 (owner only), also
  when it replaces a file that had another mode; on Windows it takes its folder's access list.
- Command line: `health` (getMarketplaceParticipations), `call <api> <operation> --param name=value`
  for any generated operation, `asin-for-sku <sku>` and `catalog-search --identifier <ean>` (both
  ask each marketplace in its own call, as the operations take one at a time). Each
  takes `--json` for one envelope `{ok, command, data, skipped}` on stdout; errors and warnings go to
  stderr; exit code 0 yes, 1 no, 2 error.
