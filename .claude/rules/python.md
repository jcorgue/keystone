---
paths:
  - "keystone/**/*.py"
  - "tests/**/*.py"
---

# Python rules

Lint, format and type check config lives in `pyproject.toml` (`[tool.ruff]`, `[tool.pyright]`). Code must pass
`ruff check` and `ruff format` unchanged, and `pyright` with no errors.

## Style

- Python ≥ 3.12. Use modern syntax (PEP 695 generics, `X | None`, `StrEnum`, `match`).
- Type hints on every function signature. Google-style docstrings (`Args:`, `Returns:`, `Raises:`).
- Line length 120.
- Catch specific exceptions only; no bare `except:` and no `except Exception` outside `cli/_shared.handle_exceptions`.
- No side effects at import time: no `mkdir`, subprocess calls or network access at module level.
- Never use `# type: ignore` to silence a real case. Narrow it (`isinstance`, explicit `None` check) and fail
  legibly. `cast` only states a type that holds at runtime but pyright can't infer (e.g. from an untyped library),
  with a comment saying why.

## Structure

- Dependency direction is `cli → plan → contract → probe`, plus `cli → repo` and `cli → scaffold → contract, repo`. `probe.py` and `repo.py` must never
  import the models. Every git call lives in `repo.py`.
- Don't over-modularize. A helper used in one place lives next to its caller. A new module needs more than one
  consumer or a clearly separate responsibility.
- No duplication: logic used twice goes into a helper; constants go into named module-level constants.
- Section headers (a `# Name` line between two `# ----------------------` lines) go in every test file, and in
  source modules long enough to mix several kinds of content or topics, e.g. `contract.py` (constants,
  validators, models…) or `probe.py` (one section per topic). Short or homogeneous modules (`cli/init.py`) go
  without; add them once a module grows into that.

## Contract (`contract.py`)

- Pattern-checked fields use reusable module-level `Annotated` aliases, not repeated `@field_validator`s.
  They apply per element on `list[...]` for free. An `Annotated` alias must be a literal module-level assignment:
  a function returning one doesn't type-check.
- Semantic checks (anything that depends on the running machine, **including environment variables**) live on
  the model that owns the data, call into `probe.py`, and return early when `_is_schema_only(info)` is true.
- Follow the config conventions in `docs/development/architecture.md` § Config contract (IEC sizes, `100%FREE`, hashes only).

## Exceptions and CLI

- Domain errors subclass `KeystoneException` with their own `exit_code` and carry structured data. They never
  exit, print or prompt. Only `cli/` decides how the process ends.
- `@app.command()` must sit **above** `@handle_exceptions`. Reversed, Typer registers the undecorated function and
  the handler never runs.
- `typer.Exit` subclasses `RuntimeError`, so `except (typer.Exit, typer.Abort): raise` must come before any broad
  handler, or clean exits get reported as errors.
- Unexpected exceptions print a full traceback (`console.print_exception()`), never a one-line summary, and exit
  with `ERROR_UNEXPECTED` (70). Never pass `show_locals=True`: frame locals may hold secrets.

## Ansible boundary

- `runner.py` is the only module that imports `ansible_runner`.
- Secrets go in `Plan.secrets`, never in `ansible_vars`, `extravars` or `envvars`: those end up on the command
  line and in runner artifacts. See `docs/development/architecture.md` § Secrets and ansible-runner.

## Tests

- pytest. Unit tests (`tests/unit/`) mock `probe` functions where they are imported; never touch real disks or
  system state. Only the integration tests (`tests/integration/`, marker `integration`) run keystone for real, in
  QEMU VMs.
- Every new validation rule or `plan` branch gets a test.
