# lib_amazon_api: public Python library for the whole Amazon Selling Partner API

## Context

pynav-web's "Amazon Inserat" button should open amazon.de/dp/<ASIN> (backlog [30] in pynav-web origin/main
OPEN-WORK.md), but nothing tells us an item's ASIN. The user wants a public library first that covers the
Amazon API completely (user 2026-12-10 19:47: "full covering von allen API optionen, neues public repo unter
projects/public/libs/lib_amazon_api - plan dort speichern, ein anderer agent soll das dann implementieren").

Decisions (AskUserQuestion, 2026-12-10):
- Scope: "Nur SP-API, alle 57" - the Selling Partner API only, every API family Amazon publishes a model for
  (57 directories under models/ in github.com/amzn/selling-partner-api-models). No Ads API, no Creators API.
- Build: "Eigener Generator" - a generator in the repo reads Amazon's Swagger 2.0 models and writes typed
  Pydantic models plus one client method per operation, on our own transport (LWA token cache, per-operation
  rate limit, 429 retry, hard deadline as in lib_shopify_graphql, RDT).

Facts: milestone 1 verified them with sources in `docs/systemdesign/sp-api-facts.md` (models repo pinned
at amzn/selling-partner-api-models d2f82d9afd02b18f3ba8ac9c4773b06a3475eb01). That file wins where this
plan and it disagree. The ones that shaped the design below:

- "57" counts directories, not APIs: 57 directories under models/, two hold only a "This API has been
  removed" stub; 73 Swagger 2.0 files carry the models, 394 operations, 2704 definitions. One directory can
  hold several APIs, so the unit of generation is one model FILE, keyed by its `info.version`.
- No SigV4 and no IAM: a request carries the LWA access token (or an RDT) in `x-amz-access-token`, plus a
  required `user-agent` (`AppName/AppVersion (Language=Python/3.x; Platform=...)`, max 500 chars).
- Nothing in the models marks an operation as grantless or restricted: the grantless list (3 scopes) and
  the RDT list are hand-kept data, each citing the docs page and its updatedAt stamp.
- Rate and burst sit in a Markdown table inside each operation's description (307 numeric, 5 `n | n`
  placeholders, 2 three-column tables, 80 none); the per-API rate-limit pages disagree with the models on 13 operations,
  fill 44 gaps and add application-wide limits; 41 operations have no rate anywhere.
  `x-amzn-RateLimit-Limit` comes only with 20x/400/404, never with a 429, and there is no Retry-After.
- Pagination has about 16 (request parameter, response path) conventions; no single name works.

The official Python SDK (amzn-sp-api) lists RDT and rate limiter as missing for Python. No Amazon
credentials exist on this machine; no code here talks to Amazon yet.

## Step A (done by the planning session)

1. Scaffold from the template (bitranox:coding-python-new-public-library): clone
   bitranox_template_py_lib into lib_amazon_api,
   remove origin, branch main, core.fileMode false, rename_dry.sh, rename.sh, reset_git_history.sh.
   GitHub and PyPI names are free (checked 2026-12-10).
2. Create the PUBLIC GitHub repo bitranox/lib_amazon_api (gh repo create, the user's request), add as origin.
3. Save this plan as docs/plans/2026-12-10-lib-amazon-api-design.md and the decisions verbatim as
   docs/plans/2026-12-10-user-decisions.jsonl; gate (make test), commit, push main.
4. Hand over: dispatch the implementing agent (opus, background, own worktree) milestone by milestone (below),
   each with this plan's path, reviewing each milestone's commits, RED proofs and gate before the next.
   No PyPI release without the user's go; before the first release the user adds a PyPI Trusted Publisher
   (owner bitranox, repo lib_amazon_api, workflow default_release_public.yml, environment pypi), checked BEFORE
   the tag this time.

## Design (the implementing agent builds this)

Layout (lib_shopify_graphql origin/master is the pattern: application/ports.py, adapters/, composition.py,
models/, config via lib_layered_config with defaultconfig.d/, lib_log_rich, rich-click CLI, import-linter):

- `spec/` - pinned copy of amzn/selling-partner-api-models (models/ and schemas/) at a recorded commit sha,
  its LICENSE/NOTICE kept; `scripts/sync_models.py` refreshes it.
- `scripts/generate/` - the generator (dev only, not in the wheel). Per model file (API and `info.version`)
  it writes `src/lib_amazon_api/apis/<api>_<version>/models.py` and `client.py`, each with an @generated
  header. The `.md` "removed" stubs are skipped and named in its report.
  - definitions -> Pydantic v2 models: response models tolerate unknown fields (Amazon adds fields), request
    models forbid them; JSON names via validation_alias + serialization_alias, serialize_by_alias; enums as
    (str, Enum) serialised by value (3.10 floor); date-time, collectionFormat csv, nested/recursive refs,
    Python keywords and name clashes handled; descriptions become docstrings.
  - operations -> one method each with keyword-only params (path, query, header, body), typed return,
    docstring with summary, rate and burst; pagination also as a generator method yielding items, from a
    per-operation (request parameter, response path) pair derived from the schema and pinned by a test.
  - constructs the facts file lists (section 7): allOf, additionalProperties, an enum without type, csv and
    multi array parameters, file-level `#/parameters`, path-item `parameters` and `x-amzn-api-sandbox*`
    keys, recursive definitions, `application/hal+json` (messaging, solicitations), builtin-shadowing
    property names, and the duplicate operationId in shippingV2 (`linkCarrierAccount` on PUT and POST:
    method names must stay unique). `deprecated: true` becomes a DeprecationWarning on call.
  - rate and burst: parsed from the description table (all three forms); an override table (hand-kept,
    from the per-API rate-limit pages, each row citing its page) wins over the model; an operation with no
    rate anywhere gets a conservative default and is listed in the report, never refused.
  - Data Kiosk queries are GraphQL text: the query string and its result stay untyped (str / JSON).
    `schemas/` (JSON Schema for feed, report and notification payloads) is not generated in milestone 3.
  - every model file found, none skipped silently: the generator reports counts and refuses an
    unhandled construct instead of dropping it.
- Transport (hand-written, `adapters/`):
  - LWA token provider (`POST https://api.amazon.com/auth/o2/token`, form-encoded; refresh_token grant, or
    grantless client_credentials with one of the hand-kept scopes), tokens live 3600 s, cached per
    client_id/seller with a refresh margin, file cache with filelock as in lib_shopify_graphql.
  - httpx2 client per region (NA/EU/FE production, `sandbox.` hosts), headers `x-amz-access-token`,
    `x-amz-date` and the required `user-agent`. No SigV4. The region comes from config, never from a
    model's `host` field (not reliable).
  - marketplace ids: the 23-store table from the facts file is built in (code -> id -> region); config may
    name stores by code (DE) or id.
  - hard deadline per call: copy `_call_with_deadline` / `_validate_timeout` from lib_shopify_graphql
    origin/master adapters/shopify_sdk.py (the local checkout is 10 commits behind; read origin/master).
  - rate limiter: token bucket per (application, seller, region, operation) seeded from the effective
    rate/burst (override table, else model, else default), plus an application-wide bucket where a rate
    page names one; adjusted by `x-amzn-RateLimit-Limit` when a 20x/400/404 carries it (best effort, may be
    absent). A 429 carries neither that header nor Retry-After: 429 and 5xx retried with exponential
    backoff, a delay cap and jitter, bounded; non-idempotent calls retried only on 429. Sandbox: 5/s
    burst 15 for every operation.
  - RDT: Tokens API createRestrictedDataToken (max 50 resources; `dataElements` only for Orders v0
    getOrder/getOrders/getOrderItems; token lives 3600 s, cached per resource set) used for the hand-kept
    restricted-operation list; the RDT replaces the LWA token in `x-amz-access-token`. Orders 2026-01-01
    needs no RDT.
  - Documents: feeds upload (createFeedDocument + presigned PUT) and report download (gzip) streamed, never
    held whole in memory.
- Errors: typed hierarchy (AuthenticationError, ThrottledError, ApiError with status and Amazon's errors
  list, TimeoutError); credentials in a class with a redacted repr; no token in any log or message.
- Config: [amazon] client_id, client_secret, refresh_token, region, marketplace_ids, seller_id, sandbox;
  [amazon.token_cache]; [amazon.http] timeouts, retries; .env.example; secrets redacted in `config`.
- CLI: info, config, config-deploy, health (getMarketplaceParticipations), a generic
  `call <family> <operation> --param k=v` with a --json envelope, and convenience commands
  `asin-for-sku <sku>` (listings getListingsItem) and `catalog-search --identifier <ean> --type EAN`.
- Python 3.10-3.15, Linux/Windows/macOS from the template's [tool.ci].

## Milestones (one implementing agent per milestone, reviewed in between)

1. Verify every unverified fact above from Amazon's docs (developer-docs.amazon.com in a browser or the
   docs repo), write them with source URLs into docs/systemdesign/sp-api-facts.md; report any that changes
   this design.
2. Generator end to end for one family (catalog-items 2022-04-01) plus transport (LWA, deadline, limiter,
   retry) against local fake servers.
3. All 73 model files generated; coverage test: operations counted in every model (394 at the pinned
   commit) == methods generated; drift test: regenerating gives the committed files.
4. RDT, documents (feeds/reports), pagination generators, CLI, docs (README, module_reference.md,
   CHANGELOG), full review (bitranox:coding-full-review).
5. Sandbox integration tests (markers integration + local_only) once the user has created SP-API
   credentials; release 0.1.0 only with the user's go.

## Verification

- `make test` green (ruff, pyright strict, import-linter, bandit, pip-audit, pytest) on Linux and
  `make test-windows`.
- Generator: coverage test and drift test above; unit tests on small Swagger fixtures, each RED-proved.
- Transport against real local sockets: a silent and a trickling server (deadline, elapsed asserted), a fake
  LWA server (token cache, refresh margin), 429 WITHOUT a rate header (limiter, retry count, backoff),
  a 200 carrying `x-amzn-RateLimit-Limit` (bucket adjusted), fake clock for buckets.
- The models' 717 `x-amzn-api-sandbox` static examples serve as request/response fixtures for the
  generated models and clients.
- After credentials exist: `lib-amazon-api health` and `asin-for-sku` against the sandbox, then production
  read-only.

## Prerequisite only the user can do

An SP-API developer registration and a self-authorized (private) app in Rotek's Seller Central, giving LWA
client_id, client_secret and refresh_token (stored outside the repo). Not needed for milestones 1-4.
The hosted sandbox documents its own app type: a sandbox application registered in the Solution Provider
Portal gives its own client id, secret and refresh token. Whether a production private app's credentials
also work against the sandbox endpoints is unverified (facts file, last section).
