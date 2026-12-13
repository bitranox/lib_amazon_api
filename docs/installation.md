# Installation

`lib_amazon_api` is a normal PEP 621 package. Every method below registers two
console commands on your PATH: `lib_amazon_api` and `lib-amazon-api`
(both point at the same CLI).

The examples use [uv](https://docs.astral.sh/uv/), a fast Rust-based replacement for
`pip`, `venv`, `pipx` and `poetry`. Nothing here requires uv; the plain `pip` equivalents
follow.

## Requirements

- Python 3.11 to 3.15, on Linux or Windows.
- Runtime dependencies (installed automatically): `httpx2` for HTTP, `pydantic` for the typed
  models, `lib-layered-config` for the settings, `filelock` for the shared token cache,
  `rich-click` and `lib_cli_exit_tools` for the command line, `rtoml` and `typing-extensions`.
  `pyproject.toml` holds the minimum versions.

## Not on PyPI yet

Until the first release (0.1.0) the package is not on PyPI: install it from the GitHub
repository, as every command below does. After the release, the PyPI form of each command is the
same command with plain `lib_amazon_api` in place of the `git+https://...` source, for example
`uv tool install lib_amazon_api` or `pip install lib_amazon_api`.

## Install uv (optional)

```bash
# Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# or, with an existing Python
python -m pip install uv
```

## 1. Into a virtual environment (uv)

```bash
uv venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
uv pip install "lib_amazon_api @ git+https://github.com/bitranox/lib_amazon_api"
```

## 2. As a persistent CLI tool (uv)

Installs into an isolated environment and puts the commands on your PATH:

```bash
uv tool install "lib_amazon_api @ git+https://github.com/bitranox/lib_amazon_api"
uv tool upgrade lib_amazon_api
```

## 3. Run once, without installing (uvx)

```bash
uvx --from "git+https://github.com/bitranox/lib_amazon_api" lib_amazon_api info
```

## 4. Plain pip

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install "git+https://github.com/bitranox/lib_amazon_api"
# editable, with dev tooling, for working on the package itself (from a clone):
pip install -e ".[dev]"
```

## 5. Per-user install (no virtualenv)

```bash
pip install --user "git+https://github.com/bitranox/lib_amazon_api"
```

This respects PEP 668, so it is refused on an externally-managed system Python. Make sure
`~/.local/bin` is on your PATH so the commands are found.

## 6. pipx

```bash
pipx install "git+https://github.com/bitranox/lib_amazon_api"
pipx upgrade lib_amazon_api
```

## 7. From build artifacts

```bash
python -m build
pip install dist/lib_amazon_api-*.whl
```

## Why we recommend uv: supply-chain protection

This repository commits a `uv.lock`. It pins every package the project needs, transitive
dependencies included, to an exact version and to the hashes of that version's files. The
`exclude-newer` setting under `[tool.uv]` in `pyproject.toml` adds a cooldown: uv leaves any
release younger than that out of the lock. Its `exclude-newer-package` table exempts two
dependencies from it, `lib-layered-config` and `lib-cli-exit-tools`: they come from the same
author as this package, which often needs a release of them younger than the cooldown. A CI run
started by hand installs from the lock, so a hijacked release that gets pulled again within the
cooldown never reaches it, and a file whose hash does not match is refused. The nightly CI run
resolves afresh instead, with a cooldown of 2 days, to find out early whether the newest releases
still work.

That protection stays in this repository. The installable package declares only lower bounds
(`>=`) for its dependencies, so a plain `pip install` takes the newest release of every transitive
dependency at the moment you run it. If one of them was hijacked an hour earlier, you get the
hijacked version. `pipx install` and `uv tool install` without options do the same.

To install the command line tool with a cooldown of your own (uv then skips any release younger
than 7 days, transitive ones included), or to run the exact tree our CI tests:

```bash
uv tool install --exclude-newer "7 days" --exclude-newer-package lib-layered-config=false --exclude-newer-package lib-cli-exit-tools=false "lib_amazon_api @ git+https://github.com/bitranox/lib_amazon_api"
git clone https://github.com/bitranox/lib_amazon_api.git && cd lib_amazon_api && uv sync --locked && uv run lib_amazon_api --help
```

If you depend on lib_amazon_api in your own project, give that project the same cooldown (7 days here, as
an example) and commit the `uv.lock` that `uv add` writes (until 0.1.0 with the source
`"lib_amazon_api @ git+https://github.com/bitranox/lib_amazon_api"`):

```toml
[tool.uv]
exclude-newer = "7 days"
exclude-newer-package = { lib-layered-config = false, lib-cli-exit-tools = false }
```

The two exemptions are the ones this repository makes: lib_amazon_api can require a release of
these two libraries that is younger than the cooldown, and without them uv finds no version that
satisfies it.
