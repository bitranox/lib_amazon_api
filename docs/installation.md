# Installation

`lib_amazon_api` is a normal PEP 621 package. Every method below registers two
console commands on your PATH: `lib_amazon_api` and `lib-amazon-api`
(both point at the same CLI).

The examples use [uv](https://docs.astral.sh/uv/), a fast Rust-based replacement for
`pip`, `venv`, `pipx` and `poetry`. Nothing here requires uv; the plain `pip` equivalents
follow.

## Requirements

- Python 3.11 to 3.15, on Linux or Windows.
- Runtime dependencies (installed automatically): `rich-click` for the CLI,
  `lib_cli_exit_tools>=2.3.4` for signal handling and exit codes, and `rtoml>=0.13`
  for TOML parsing.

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
uv pip install lib_amazon_api
# from GitHub instead of PyPI:
uv pip install "git+https://github.com/bitranox/lib_amazon_api"
```

## 2. As a persistent CLI tool (uv)

Installs into an isolated environment and puts the commands on your PATH:

```bash
uv tool install lib_amazon_api
uv tool upgrade lib_amazon_api
# from GitHub:
uv tool install --from "git+https://github.com/bitranox/lib_amazon_api.git" lib-amazon-api
```

## 3. Run once, without installing (uvx)

```bash
uvx lib_amazon_api info
uvx --from "git+https://github.com/bitranox/lib_amazon_api.git" lib_amazon_api info
```

## 4. Plain pip

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install lib_amazon_api
# from GitHub:
pip install "git+https://github.com/bitranox/lib_amazon_api"
# editable, with dev tooling, for working on the package itself:
pip install -e ".[dev]"
```

## 5. Per-user install (no virtualenv)

```bash
pip install --user lib_amazon_api
```

This respects PEP 668, so it is refused on an externally-managed system Python. Make sure
`~/.local/bin` is on your PATH so the commands are found.

## 6. pipx

```bash
pipx install lib_amazon_api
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
release younger than that out of the lock. CI installs from the lock, so a hijacked release that
gets pulled again within the cooldown never reaches our builds, and a file whose hash does not
match is refused.

That protection stays in this repository. The installable package declares only lower bounds
(`>=`) for its dependencies, so a plain `pip install` takes the newest release of every transitive
dependency at the moment you run it. If one of them was hijacked an hour earlier, you get the
hijacked version. `pipx install` and `uv tool install` without options do the same.

To install the command line tool with a cooldown of your own (uv then skips any release younger
than 7 days, transitive ones included), or to run the exact tree our CI tests:

```bash
uv tool install --exclude-newer "7 days" lib_amazon_api
git clone https://github.com/bitranox/lib_amazon_api.git && cd lib_amazon_api && uv sync --locked && uv run lib_amazon_api --help
```

If you depend on lib_amazon_api in your own project, give that project the same cooldown (7 days here, as
an example) and commit the `uv.lock` that `uv add lib_amazon_api` writes:

```toml
[tool.uv]
exclude-newer = "7 days"
```

