# Open work

One item per line: `- [ ] (first raised) [rank] ORIGIN: what | size: left | open: why | next: action`.
A solved item's line is deleted in the commit that solves it, the reason in that commit message.
The milestones build on each other: work them in rank order. The design is
`docs/plans/2026-12-10-lib-amazon-api-design.md`.

- [ ] (2026-12-10) [10] USER: milestone 1 - verify every SP-API fact the design marks as not verified (LWA grants and scopes, SigV4, RDT operations, rate-limit header, endpoints, marketplace ids, sandbox, model file and operation counts, pagination) into docs/systemdesign/sp-api-facts.md with sources | size: one facts file | open: in flight on branch m1-facts (started 2026-12-10) | next: review the branch's facts file and its plan-changing facts, merge to main
- [ ] (2026-12-10) [20] USER: milestone 2 - generator end to end for catalog-items 2022-04-01 plus the transport (LWA token cache, hard deadline, per-operation rate limiter, 429 retry) tested against local fake servers | size: generator core plus transport, largest single milestone | open: waits on [10] | next: brief one implementing agent with the design and the facts file
- [ ] (2026-12-10) [30] USER: milestone 3 - generate all SP-API model families; coverage test (operations in every model == methods generated) and drift test (regenerating gives the committed files) | size: every family, unknown constructs to handle | open: waits on [20] | next: run the generator over the pinned spec and fix what it refuses
- [ ] (2026-12-10) [40] USER: milestone 4 - restricted data tokens, feeds and reports documents (streamed), pagination generators, CLI (health, call, asin-for-sku, catalog-search), docs, full review | size: several features plus review | open: waits on [30] | next: brief after [30]
- [ ] (2026-12-10) [50] USER: milestone 5 - sandbox integration tests (markers integration + local_only) | size: tests plus .env.example | open: blocked on the maintainer's SP-API developer registration and a private app (LWA client id, secret, refresh token) | next: ask whether credentials exist once [40] is done
- [ ] (2026-12-10) [60] USER: first PyPI release 0.1.0 | size: bump, tag, release | open: blocked on the maintainer's go, and a PyPI Trusted Publisher (repo lib_amazon_api, workflow default_release_public.yml, environment pypi) entered before the tag | next: after [50], check the publisher on PyPI, then ask for the go
