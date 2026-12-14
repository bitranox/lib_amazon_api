# Development

[Back to the README](../README.md)

The `Makefile` is a thin wrapper around [bmk](https://pypi.org/project/bmk/), the bitranox
build/test/release runner. It does not contain project logic; it forwards each target to bmk.

Do not edit the `Makefile`. Its first line (`# BMK MAKEFILE <version>`) marks it as
generated, and bmk overwrites it on upgrade. Remove that line only if you deliberately want a
custom, unmanaged Makefile.

## How bmk is wired

- bmk is installed once per machine, in uv's own tool directory, and holds only itself and
  its toolchain (pyright, ruff, and so on).
- Your project's dependencies live in the project's own `.venv`, which bmk provisions and
  syncs from `pyproject.toml`. That `.venv` is the environment your tests, pyright and
  pip-audit all run against.
- The `.venv` is disposable: delete it and the next `make` rebuilds it. bmk is re-resolved on
  every invocation, so a new bmk release is picked up automatically.

You need `uv` and `make` on PATH; bmk bootstraps itself on first use.

## Common targets

Options for bmk go through `ARGS=` (`make test ARGS=--human`): a bare `make test --human` is read by
make itself, which refuses an option it does not know. Run `make help` for the complete,
authoritative list; the table below is the everyday subset.

| Target                | Aliases           | What it does                                            |
|-----------------------|-------------------|---------------------------------------------------------|
| `test`                | `t`               | Full local gate: lint, type-check, tests with coverage. |
| `test-all`            |                   | Run pytest + pyright on every declared Python version.  |
| `testintegration`     | `testi`, `ti`     | Integration tests only.                                 |
| `codecov`             | `coverage`, `cov` | Upload the coverage report to Codecov.                  |
| `build`               | `bld`             | Build wheel and sdist.                                  |
| `run`                 |                   | Run the project CLI.                                    |
| `clean`               | `cln`, `cl`       | Remove build artifacts and caches.                      |
| `bump-patch`          |                   | Bump patch version `X.Y.(Z+1)`.                         |
| `bump-minor`          |                   | Bump minor version `X.(Y+1).0`.                         |
| `bump-major`          |                   | Bump major version `(X+1).0.0`.                         |
| `commit`              | `c`               | Commit with a timestamped message.                      |
| `push`                | `psh`, `p`        | Run tests, commit, and push.                            |
| `release`             | `rel`, `r`        | Create a versioned release (tag + GitHub release).      |
| `ship`                | `sh`              | Gate, push, release; see [Releasing](#releasing).       |
| `dependencies`        | `deps`, `d`       | Check and list project dependencies.                    |
| `dependencies-update` |                   | Update dependencies to their latest versions.           |
| `dev`                 |                   | Editable install with dev extras.                       |
| `install`             |                   | Editable install, no dev extras.                        |
| `info`                |                   | Print resolved package metadata.                        |
| `version-current`     |                   | Print the current version.                              |

## What `make test` runs

`make test` is the single local gate, and the one a release rests on. It runs in stages:

1. It raises outdated dependency floors in `pyproject.toml` and re-locks `uv.lock`, then formats
   the code with Ruff and applies Ruff's fixes. These stages change the working tree; commit what
   they changed.
2. Then, side by side: Ruff (lint and format check), Pyright in strict mode, import-linter (the
   layer contracts in `pyproject.toml`), Bandit, pip-audit, Pytest with coverage (including the
   doctests in the source modules), ShellCheck and PSScriptAnalyzer where the project has shell or
   PowerShell scripts, and a check that no `subprocess` or `asyncio` call passes an `env=` that drops
   the caller's environment.
3. Last, because `[tool.ci].os` lists a Windows runner, the test suite on a Windows host, when bmk
   is configured with one.

It runs against the project `.venv`, which bmk syncs first.

## Commit messages

Pass a commit message with `MSG=`, not `ARGS=`:

```bash
make push MSG="fix(cli): correct exit code on --no-traceback"
```

`ARGS=` is re-parsed by the shell, so punctuation like `( ) ; $ \`` breaks or executes and a
newline is impossible. `MSG=` is passed through the environment and is safe for any text. With
no message, `make push fix the thing` also works: bare trailing words become a plain one-line
message.

## Versioning and metadata

- `pyproject.toml` `[project]` is the single source of truth for version and metadata.
- `src/lib_amazon_api/__init__conf__.py` holds static constants. Its version line is synced from
  `pyproject.toml` by `make bump-*`, `make commit` and `make push`; `make test` does not touch it.
  Runtime code imports these constants instead of querying `importlib.metadata`.
- Change the version only through `make bump-patch`, `make bump-minor` or `make bump-major`: they
  write `pyproject.toml`, sync `__init__conf__.py`, re-lock `uv.lock` and turn the
  `## [Unreleased]` heading of `CHANGELOG.md` into the release heading. Never hand-edit the
  version.
- The console command names live in `pyproject.toml` `[project.scripts]`.

## Releasing

1. Write the release's entries under `## [Unreleased]` in `CHANGELOG.md` first: the bump turns
   that heading into the release heading, so a bump over an empty block ships an empty release.
2. Bump the version (`make bump-patch` / `-minor` / `-major`).
3. `make release` tags the commit and creates the GitHub release, or `make ship` runs the local
   gate, pushes and releases; it waits for GitHub CI only with `ARGS=--ci`, which starts a CI run
   first.
4. The release workflow publishes to PyPI from the tag through a PyPI Trusted Publisher (OIDC); no
   API token is used, and the release run fails while a `PYPI_API_TOKEN` secret still exists.

## Continuous integration

Workflows live under `.github/workflows/` and are managed by the shared
`default_cicd_public` template. Do not edit them in this repo.

- `default_cicd_public.yml` - lint, type-check and test across `ubuntu-latest` and
  `windows-latest` and CPython 3.11 through 3.15, then build. It runs nightly and when started by
  hand (`workflow_dispatch`, or `make ship ARGS=--ci`); a push or a pull request starts no run.
- `default_release_public.yml` - on a pushed tag matching `v*`, or when started by hand, build and
  publish to PyPI.
- `codeql.yml` - CodeQL security analysis, weekly and when started by hand.

> `.github/` is off-limits for manual edits. Change CI by editing the `default_cicd_public`
> template and redistributing it, never by editing this repo's `.github/`.
