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

Facts measured so far: models are Swagger 2.0 JSON, Apache-2.0; each model states per-operation rate and
burst (catalog searchCatalogItems 2/2, listings getListingsItem 5/10); hosts sellingpartnerapi-na/-eu/-fe
.amazon.com; the official Python SDK (amzn-sp-api) lists RDT and rate limiter as missing for Python. NOT
verified from a primary source (developer-docs.amazon.com was unreadable by fetch): LWA token endpoint and
grants, that SigV4 is no longer required, grantless scopes, which operations need an RDT, rate-limit header
semantics, marketplace ids (Amazon.de A1PA6795UKMFR9 from the community lib), sandbox behaviour. No Amazon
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
- `scripts/generate/` - the generator (dev only, not in the wheel). Per API family and version it writes
  `src/lib_amazon_api/apis/<family>_<version>/models.py` and `client.py`, each with an @generated header.
  - definitions -> Pydantic v2 models: response models tolerate unknown fields (Amazon adds fields), request
    models forbid them; JSON names via validation_alias + serialization_alias, serialize_by_alias; enums as
    (str, Enum) serialised by value (3.10 floor); date-time, collectionFormat csv, nested/recursive refs,
    Python keywords and name clashes handled; descriptions become docstrings.
  - operations -> one method each with keyword-only params (path, query, body), typed return, docstring with
    summary, rate and burst; pagination (nextToken / pageToken) also as a generator method yielding items.
  - every family and version found, none skipped silently: the generator reports counts and refuses an
    unhandled construct instead of dropping it.
- Transport (hand-written, `adapters/`):
  - LWA token provider (refresh_token grant; grantless client_credentials with scope), cached per
    client_id/seller with a refresh margin, file cache with filelock as in lib_shopify_graphql.
  - httpx2 client per region (NA/EU/FE, sandbox hosts), x-amz-access-token header; SigV4 only if the
    verification says it is still needed.
  - hard deadline per call: copy `_call_with_deadline` / `_validate_timeout` from lib_shopify_graphql
    origin/master adapters/shopify_sdk.py (the local checkout is 10 commits behind; read origin/master).
  - rate limiter: token bucket per (seller, operation) seeded from the model's rate/burst, adjusted by the
    x-amzn-RateLimit-Limit header; 429 and 5xx retried with backoff and jitter, bounded; non-idempotent
    calls retried only on 429.
  - RDT: Tokens API createRestrictedDataToken used for restricted operations (list from Amazon's docs).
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
3. All 57 families generated; coverage test: operations counted in every model == methods generated;
   drift test: regenerating gives the committed files.
4. RDT, documents (feeds/reports), pagination generators, CLI, docs (README, module_reference.md,
   CHANGELOG), full review (bitranox:coding-full-review).
5. Sandbox integration tests (markers integration + local_only) once the user has created SP-API
   credentials; release 0.1.0 only with the user's go.

## Verification

- `make test` green (ruff, pyright strict, import-linter, bandit, pip-audit, pytest) on Linux and
  `make test-windows`.
- Generator: coverage test and drift test above; unit tests on small Swagger fixtures, each RED-proved.
- Transport against real local sockets: a silent and a trickling server (deadline, elapsed asserted), a fake
  LWA server (token cache, refresh margin), 429 with header (limiter, retry count), fake clock for buckets.
- After credentials exist: `lib-amazon-api health` and `asin-for-sku` against the sandbox, then production
  read-only.

## Prerequisite only the user can do

An SP-API developer registration and a self-authorized (private) app in Rotek's Seller Central, giving LWA
client_id, client_secret and refresh_token (stored outside the repo). Not needed for milestones 1-4.
