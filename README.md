# lib_amazon_api

<!-- Badges -->
[![CI](https://github.com/bitranox/lib_amazon_api/actions/workflows/default_cicd_public.yml/badge.svg)](https://github.com/bitranox/lib_amazon_api/actions/workflows/default_cicd_public.yml)
[![CodeQL](https://github.com/bitranox/lib_amazon_api/actions/workflows/codeql.yml/badge.svg)](https://github.com/bitranox/lib_amazon_api/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Open in Codespaces](https://img.shields.io/badge/Codespaces-Open-blue?logo=github&logoColor=white&style=flat-square)](https://codespaces.new/bitranox/lib_amazon_api?quickstart=1)
[![PyPI](https://img.shields.io/pypi/v/lib_amazon_api.svg)](https://pypi.org/project/lib_amazon_api/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/lib_amazon_api.svg)](https://pypi.org/project/lib_amazon_api/)
[![Code Style: Ruff](https://img.shields.io/badge/Code%20Style-Ruff-46A3FF?logo=ruff&labelColor=000)](https://docs.astral.sh/ruff/)
[![codecov](https://codecov.io/gh/bitranox/lib_amazon_api/graph/badge.svg?token=UFBaUDIgRk)](https://codecov.io/gh/bitranox/lib_amazon_api)
[![Maintainability](https://qlty.sh/badges/041ba2c1-37d6-40bb-85a0-ec5a8a0aca0c/maintainability.svg)](https://qlty.sh/gh/bitranox/projects/lib_amazon_api)
[![security: bandit](https://img.shields.io/badge/security-bandit-yellow.svg)](https://github.com/PyCQA/bandit)

A typed Python client for the whole Amazon Selling Partner API (SP-API): every API family Amazon
publishes a model for, generated from Amazon's own Swagger models, on a transport that handles
Login with Amazon tokens, per-operation rate limits, retries and restricted data tokens.

**Status: in development, not released.** The design is in
[docs/plans/2026-12-10-lib-amazon-api-design.md](docs/plans/2026-12-10-lib-amazon-api-design.md).

## License

MIT, see [LICENSE](LICENSE). Amazon's Selling Partner API models, which the client is generated
from, are licensed under Apache-2.0 by Amazon.
