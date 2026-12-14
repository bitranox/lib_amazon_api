# Contributing

Thanks for helping improve **lib_amazon_api**. This page covers the day-to-day
workflow and the checks a change must pass before it merges. For the tooling details, see
[docs/development.md](docs/development.md).

## 1. Workflow

1. Fork and branch with a short, imperative name (`feature/cli-extension`, `fix/exit-code`).
2. Keep commits focused; leave unrelated refactors out of the change.
3. Run `make test` locally before pushing.
4. Update the docs and `CHANGELOG.md` for anything your change affects.
5. Open a pull request and reference any relevant issues. CI runs nightly and when started by hand,
   not on a push or a pull request, so your local `make test` is the check a pull request has.

## 2. Commits and pushes

- Write imperative commit subjects (`Add a catalog-search option`, `Fix CLI exit codes`).
- `make test` runs the full lint/type/test pipeline, and it changes the working tree first: it
  raises outdated dependency floors in `pyproject.toml` and re-locks `uv.lock`, formats with Ruff and
  applies Ruff's fixes. Look at `git status` after it and commit what it changed.
- `make push` runs the tests, commits, and pushes. Pass the message with `MSG="..."` (safe for
  any punctuation or newline); `make push fix the thing` also works for a plain one-line
  message. See [docs/development.md](docs/development.md#commit-messages).

## 3. Coding standards

- Follow Clean Architecture and SOLID: each module sits in one layer and imports only the layers
  below it.
- Keep the layer direction intact: `__main__` over `cli`, over `typed_click`, over
  `composition` and `commands`, over `documents`, over `schemas`, over `restricted_token_issuer`,
  over `adapters`, `apis` and `config`, over `application`, over `domain`, over `__init__conf__`.
  A second contract forbids `domain` and `application` to import pydantic, httpx2, filelock, the
  configuration and logging libraries, or click and rich. `make test` and CI enforce both
  (`[tool.importlinter]` in `pyproject.toml`) with import-linter.
- Prefer small, single-purpose modules and functions.
- `snake_case` for functions and modules, `PascalCase` for classes.
- Modern type hints (`X | None` over `Optional[X]`), Google-style docstrings with doctests.
- All imports at module top; declare the public surface with `__all__`.
- Keep runtime dependencies minimal; reach for the standard library where practical.

## 4. Tests

- `make test` runs Ruff (lint + format check), Pyright (strict), import-linter, Bandit,
  pip-audit, and Pytest with coverage, including the module doctests. It runs against the
  project `.venv`, which bmk syncs first.
- Name tests for the behavior under test and keep each case focused.
- Mark OS constraints with the provided markers (`@pytest.mark.os_agnostic`,
  `@pytest.mark.os_windows`, and the rest declared in `pyproject.toml`).
- Mark a test that needs an external resource (Amazon's sandbox, a network service) with both
  `@pytest.mark.integration` and `@pytest.mark.local_only`: `integration` keeps it out of
  `make test` (it runs via `make testintegration`), and `local_only` keeps it out of CI, which
  deselects only that marker.
- When you add or change a CLI behavior or metadata, update the matching test in
  `tests/test_cli.py` (the root group, `info`, `main`), `tests/test_cli_commands.py` (the SP-API
  commands), `tests/test_metadata.py`, or `tests/test_module_entry.py`.

## 5. Before opening a PR

- [ ] `make test` passes locally.
- [ ] Docs (`README.md`, `docs/*`) are updated for the change.
- [ ] No build artifacts or virtual environments are committed.
- [ ] The version changes only through `make bump-patch`, `make bump-minor` or `make bump-major`
      (they also rewrite `src/lib_amazon_api/__init__conf__.py` and re-lock `uv.lock`); never by
      hand.

## 6. Security and configuration

- Never commit secrets. Tokens (Codecov, GitHub) and SP-API credentials belong in `.env`
  (git-ignored) or CI secrets. Releases publish through a PyPI Trusted Publisher, never a token.
- Sanitize any payload before you log or render it.
