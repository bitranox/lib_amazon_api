# Open work

One item per line: `- [ ] (first raised) [rank] ORIGIN: what | size: left | open: why | next: action`.
A solved item's line is deleted in the commit that solves it, the reason in that commit message.
The milestones build on each other: work them in rank order. The design is
`docs/plans/2026-12-10-lib-amazon-api-design.md`.

- [ ] (2026-12-10) [40] USER: milestone 4 - restricted data tokens, feeds and reports documents (streamed), CLI (health, call, asin-for-sku, catalog-search), docs, full review (the pagination generators already shipped in milestone 3) | size: several features plus review | open: ready; the user decided [45] (lenient responses, 2026-12-10, record in docs/plans/2026-12-10-user-decisions.jsonl) | next: brief one agent with [45]'s implementation folded in, plus [90], [100] and [110]
- [ ] (2026-12-10) [50] USER: milestone 5 - sandbox integration tests (markers integration + local_only) | size: tests plus .env.example | open: blocked on the maintainer's SP-API developer registration and a private app (LWA client id, secret, refresh token); the docs describe a separate sandbox application (Solution Provider Portal, its own client id, secret and refresh token), and whether production private-app credentials work on the sandbox hosts is unverified | next: ask whether credentials exist, and of which app type, once [40] is done
- [ ] (2026-12-10) [60] USER: first PyPI release 0.1.0 | size: bump, tag, release | open: blocked on the maintainer's go, and a PyPI Trusted Publisher (repo lib_amazon_api, workflow default_release_public.yml, environment pypi) entered before the tag | next: after [50], check the publisher on PyPI, then ask for the go
- [ ] (2026-12-10) [70] FOUND: typed models for the JSON Schema payloads in the spec's schemas/ (5 feed, 22 report, 26 notification schemas, draft-07; not Swagger), which the design leaves out of milestone 3 | size: unknown, a second generator input format | open: a scope question for the maintainer: full coverage was asked for the API, these type the documents and notifications the API carries | next: ask once [40] is done whether 0.1.0 should include them
