# Module Reference: lib_amazon_api

## Status

Template / Scaffold (v2.0.0)

## Links & References

**Repository:** https://github.com/bitranox/lib_amazon_api
**PyPI:** https://pypi.org/project/lib-amazon-api/
**Documentation:** README.md, INSTALL.md, DEVELOPMENT.md, CONTRIBUTING.md, CHANGELOG.md
**Related Files:**

* src/lib_amazon_api/__init__.py (public API surface)
* src/lib_amazon_api/behaviors.py (domain behaviors)
* src/lib_amazon_api/cli.py (rich-click CLI adapter)
* src/lib_amazon_api/typed_click.py (strict-typed click decorator wrappers)
* src/lib_amazon_api/__init__conf__.py (static metadata / platform adapter)
* src/lib_amazon_api/__main__.py (python -m entry point)
* src/lib_amazon_api/py.typed (PEP 561 marker)
* tests/test_behaviors.py, tests/test_cli.py, tests/test_metadata.py, tests/test_module_entry.py

---

## Problem Statement

Starting a new backward-compatible Python library that ships a registered CLI command
means re-solving the same structural problems every time:

1. A clean separation between the command-line transport and the domain logic it calls.
2. A single, auditable source of package metadata that stays in sync with `pyproject.toml`.
3. A strict-typed (pyright) codebase without disabling rules for third-party gaps.
4. Consistent entry points for both console scripts and `python -m` execution.
5. Enforced import contracts so the transport never leaks into the domain layer.

This package is the scaffold that answers those once, so a new library starts from a
working, tested, lint-clean baseline rather than an empty `src/`.

---

## Solution Overview

`lib_amazon_api` provides:

1. **Layered Skeleton** - CLI adapter, domain behaviors, and a metadata/platform adapter
   with enforced dependency direction.
2. **Placeholder Domain** - `emit_greeting`, `raise_intentional_failure`, and `noop_main`
   exercise the success, failure, and no-op paths end to end.
3. **rich-click CLI** - `info`, `hello`, and `fail` commands plus a global
   `--traceback/--no-traceback` toggle, with signal handling, error rendering, and
   exit-code translation delegated to `lib_cli_exit_tools`.
4. **Strict Typing** - pyright strict mode, with the single untyped third-party boundary
   isolated in `typed_click.py`.
5. **Generated Metadata** - constants in `__init__conf__.py` kept in sync with
   `pyproject.toml` by development automation, so runtime code never queries
   `importlib.metadata`.

---

## Architecture Integration

**Layer Structure:**
```
CLI Layer (cli.py, typed_click.py, __main__.py)
    | imports
Domain Layer (behaviors.py)              <- no framework dependencies
    ^
    | imports (metadata only)
Platform Adapter (__init__conf__.py)     <- static package metadata
```

**Data Flow:**
1. A console script or `python -m` invocation calls `cli.main()`.
2. `main()` turns tracebacks on in `lib_cli_exit_tools.config` for the run and hands the click
   group to `lib_cli_exit_tools.run_cli()`; the root group's callback then records the
   `--traceback/--no-traceback` flag as click parsed it.
3. Each command delegates to a behavior helper (`emit_greeting`, `raise_intentional_failure`)
   or to `__init__conf__.print_info()`.
4. `run_cli()` translates the outcome into an exit code: 0 on plain success, whatever the
   command passed to `ctx.exit()`, 130 on Ctrl-C, and an errno-derived code for an escaping
   exception.

**Dependency Direction:** CLI depends on behaviors, never the reverse. This is enforced in
CI by import-linter (`tool.importlinter` contract "CLI depends on behaviors only").

**Dependencies:**
* **Runtime:** `lib_cli_exit_tools>=2.3.4` (signals, error rendering, exit codes),
  `rich-click>=1.9.8`, `rtoml>=0.13.0`.
* **Development:** pytest, ruff, pyright, bandit, build, twine, import-linter, pip-audit,
   pydantic, textual (install with the `[dev]` extra).

---

## Core Components

### `__init__` Module (Public API)

Re-exports the stable public surface so importers depend on the package, not its internal
module layout.

**Exports:** `CANONICAL_GREETING`, `WritableStream`, `emit_greeting`, `noop_main`,
`print_info`, `raise_intentional_failure`.

**Location:** src/lib_amazon_api/__init__.py

---

### `behaviors` Module (Domain Layer)

Framework-free helpers that other modules import instead of duplicating literals.

#### `WritableStream` (Protocol)

**Purpose:** Structural type for any object exposing `write(str) -> object`. `flush` is
optional and duck-typed at runtime.

**Location:** src/lib_amazon_api/behaviors.py:28

---

#### `CANONICAL_GREETING`

**Purpose:** Single source of the greeting text (`"Hello World"`) shared by the CLI and tests.

**Location:** src/lib_amazon_api/behaviors.py:38

---

#### `emit_greeting(*, stream: WritableStream | None = None) -> None`

**Purpose:** Write the canonical greeting plus a newline to the target stream, flushing when
the stream supports it.

**Input:** `stream` (optional) - text stream to receive the greeting; defaults to
`sys.stdout`.

**Output:** None (writes to the stream).

**Location:** src/lib_amazon_api/behaviors.py:61

**Example:**
```python
from io import StringIO
from lib_amazon_api import emit_greeting

buffer = StringIO()
emit_greeting(stream=buffer)
assert buffer.getvalue() == "Hello World\n"
```

---

#### `raise_intentional_failure() -> None`

**Purpose:** Always raise `RuntimeError("I should fail")` so transports and tests can exercise
failure and traceback handling.

**Raises:** `RuntimeError` unconditionally.

**Location:** src/lib_amazon_api/behaviors.py:91

---

#### `noop_main() -> None`

**Purpose:** Explicit placeholder callable for tools that expect a module-level `main` while
the domain is still stubbed. Performs no work.

**Location:** src/lib_amazon_api/behaviors.py:112

---

### `cli` Module (Transport Adapter)

Wires the behavior helpers into a rich-click interface.

#### `CliContext` (dataclass)

**Purpose:** Typed replacement for Click's untyped `ctx.obj` dict.

**Attributes:** `traceback: bool = True` - whether to show a full traceback on error.

Declared with `slots=True`, so assigning an attribute the class does not define raises
instead of silently attaching it to the shared context object.

**Location:** src/lib_amazon_api/cli.py:56

---

#### Command group: `cli`

**Purpose:** Root group carrying the global `--traceback/--no-traceback` flag and the
`--version` option. Its callback records the flag as click parsed it in `CliContext` and in
`lib_cli_exit_tools.config`. With no subcommand it prints help, with or without the flag.

**Location:** src/lib_amazon_api/cli.py:87

---

#### Command: `info`

**Purpose:** Print resolved package metadata via `__init__conf__.print_info()`.

**Location:** src/lib_amazon_api/cli.py:120

---

#### Command: `hello`

**Purpose:** Demonstrate the success path by emitting the canonical greeting.

**Location:** src/lib_amazon_api/cli.py:126

---

#### Command: `fail`

**Purpose:** Demonstrate error handling by calling `raise_intentional_failure()`.

**Location:** src/lib_amazon_api/cli.py:132

---

#### `main(argv: Sequence[str] | None = None) -> int`

**Purpose:** Entry point for console scripts and `python -m`. Turns tracebacks on in
`lib_cli_exit_tools.config` for the run (the root callback then sets the parsed flag), runs
the command group through `lib_cli_exit_tools.run_cli()`, which installs signal handlers,
renders any escaping exception to stderr, and translates the outcome into an exit code, and
restores the configuration afterwards.

**Input:** `argv` (optional) - argument sequence; `None` uses `sys.argv[1:]`.

**Output:** Exit code (0 on plain success, the command's own `ctx.exit()` code, 130 on
Ctrl-C, an errno-derived code on an escaping exception).

**Location:** src/lib_amazon_api/cli.py:138

---

### `typed_click` Module (Type Boundary)

**Purpose:** Wrap click's `option` and `version_option` behind fully-known signatures so the
rest of the CLI stays strict-clean under pyright. The only `# pyright: ignore` for this
third-party gap lives here.

**Exports:** `option`, `version_option`.

**Location:** src/lib_amazon_api/typed_click.py

---

### `__init__conf__` Module (Platform Adapter)

**Purpose:** Expose static package metadata (name, title, version, homepage, author,
`shell_command`, and the `LAYEREDCONF_*` identifiers for lib_layered_config paths) as
module-level constants, kept in sync with `pyproject.toml` by automation.

**Key function:** `print_info() -> None` renders the metadata block for the CLI `info`
command.

**Location:** src/lib_amazon_api/__init__conf__.py

---

### `__main__` Module (Module Entry Point)

**Purpose:** Bridge `python -m lib_amazon_api` to `cli.main()`, exiting with its
return code.

**Location:** src/lib_amazon_api/__main__.py

---

## Implementation Details

**Exit-code translation (`lib_cli_exit_tools.run_cli`):**
1. Click runs with `standalone_mode=False`, so a command that calls `ctx.exit(n)` *returns*
   `n` instead of raising it, and `run_cli` reports that code. A command that simply
   finishes returns `None` and exits 0. This keeps "ran fine, the answer is no" distinct
   from success, which needs `lib_cli_exit_tools>=2.3.4`.
2. `SystemExit` yields its integer payload; `KeyboardInterrupt` yields 130; a `ClickException`
   shows itself and yields its own code.
3. Anything else is mapped through errno / platform conventions, defaulting to 1.

**Traceback handling:**
- Click's own parse decides the flag: the root group's callback writes it to
  `lib_cli_exit_tools.config`, so the last of `--traceback`/`--no-traceback` wins and a
  `--no-traceback` that click reads as an option's value is not a flag. `main()` turns
  tracebacks on for the run and restores the configuration afterwards, so an error raised
  before the callback runs shows a traceback. A usage error click raises while parsing
  (unknown command or option) is printed as click's message with exit code 2, never a
  traceback.
- `run_cli` then renders either a full rich traceback or a single red one-line summary to
  stderr, depending on that toggle.

**Metadata sync:**
- Constants in `__init__conf__.py` mirror `pyproject.toml`. After changing project metadata,
  `make test` regenerates the module before commit, so runtime code never calls
  `importlib.metadata`.

---

## Testing Approach

**Test modules:**
- `tests/test_behaviors.py` - domain helpers (`emit_greeting`, `raise_intentional_failure`,
  `noop_main`) and the `WritableStream` contract.
- `tests/test_cli.py` - command dispatch, exit codes, and the traceback toggle.
- `tests/test_metadata.py` - metadata constants and `print_info` rendering.
- `tests/test_module_entry.py` - the `python -m` entry point.
- `tests/conftest.py` - shared fixtures.

**Doctests:** enabled via `--doctest-modules` (see `tool.pytest.ini_options`), so the
docstring examples in `behaviors.py`, `cli.py`, and `__init__conf__.py` run as tests.

**Markers:** `os_agnostic`, `os_windows`, `os_macos`, `os_posix`, `os_linux` scope tests to
platforms; `local_only` marks tests needing a local resource CI lacks (skipped in CI);
`integration` marks tests needing an external resource (SMTP, database, API) and runs via
`make testintegration`. The template declares `integration` for projects scaffolded from it
but ships no integration tests of its own, so that target collects nothing here.

**Coverage gate:** `fail_under = 85` over `src/lib_amazon_api`.

---

## Known Limitations & Future Enhancements

**By design (do not "fix"):**
- Python 3.10 is the baseline, matching the floor of the bitranox runtime libraries this
  template builds on.
- `from __future__ import annotations` is kept across modules for consistency and forward
  compatibility, even though `X | None` needs no import from 3.10 on.
- The domain layer is a placeholder: `emit_greeting`, `raise_intentional_failure`, and
  `noop_main` exist to prove the wiring, not to provide features.

**When adapting this template:**
- Replace the placeholder behaviors with the library's real domain logic.
- Extend the import-linter contract as new layers are added.
- Keep the metadata constants and `pyproject.toml` in sync via the automation.

---

## Security Considerations

- **No untrusted input:** the CLI commands take no external data; `emit_greeting` writes only
  the constant greeting.
- **Type boundary isolated:** the single untyped third-party surface is quarantined in
  `typed_click.py`; the rest is strict-typed.
- **Dependency hygiene:** `pip-audit` runs in CI. `tool.pip-audit.ignore-vulns` is empty as of
  2.0.0 because the tree audits clean; an id belongs there only when another dependency caps
  the package below the fix, or when no fixed release exists. Removing the capper is preferred:
  `codecov-cli` is commented out (not deleted) to keep click above the CVE-2026-7246 fix.

---

## Documentation & Resources

**Internal References:**
* README.md - overview and usage
* INSTALL.md - installation, including the `[dev]` extra
* DEVELOPMENT.md - developer workflow and make targets
* CONTRIBUTING.md - contribution guidelines
* CHANGELOG.md - version history

**External References:**
* rich-click documentation: https://github.com/ewels/rich-click
* Click documentation: https://click.palletsprojects.com/
* import-linter documentation: https://import-linter.readthedocs.io/
* PEP 561 (py.typed): https://peps.python.org/pep-0561/

---

## Version History

**v2.0.0 (2026-07-29):**
- Raised the baseline to Python 3.10 and dropped every `python_version` environment marker
  from the dependency lists.
- Adopted `lib_cli_exit_tools>=2.3.4` for signal handling, error rendering, and exit-code
  translation, replacing the local `_exit_code_from` / `_print_error` helpers. This also fixed
  `main()` discarding a command's `ctx.exit()` code and moved error output to stderr.

**v1.1.2 (2026-06-14):**
- Added `typed_click.py` facade wrapping rich-click's `option` / `version_option` decorators
  behind explicit signatures, keeping the CLI strict-clean under pyright without disabling the
  rule.

**v1.1.1 (2026-02-18):**
- Added `__all__` to `__init__conf__.py`; pinned `rtoml` / `pip-audit` for the 3.9 baseline.

**v1.1.0 (2026-02-18):**
- Added the `WritableStream` Protocol for narrower stream typing in `behaviors.py`.

---

## Quick Reference

```python
# Python API
from lib_amazon_api import (
    CANONICAL_GREETING,
    WritableStream,
    emit_greeting,
    noop_main,
    print_info,
    raise_intentional_failure,
)

from io import StringIO

buffer = StringIO()
emit_greeting(stream=buffer)  # writes "Hello World\n"
```

```bash
# CLI usage
lib_amazon_api info          # print resolved metadata
lib_amazon_api hello         # emit the canonical greeting
lib_amazon_api fail          # exercise the failure path
lib_amazon_api --no-traceback fail   # one-line error, no traceback

python -m lib_amazon_api hello       # module entry point
```
