---
paths:
  - "keystone/**/*.py"
  - "tests/**/*.py"
---

# Python rules

Lint, format and type check config lives in `pyproject.toml` (`[tool.ruff]`, `[tool.pyright]`). Code must pass
`ruff check` and `ruff format` unchanged, and `pyright` with no errors. pyright runs in strict mode on the package;
tests keep basic strictness (their own execution environment).

## Style

- Python ≥ 3.12. Use modern syntax (PEP 695 generics, `X | None`, `StrEnum`, `match`).
- Type hints on every function signature. Google-style docstrings (`Args:`, `Returns:`, `Raises:`).
- Line length 120.
- Catch specific exceptions only; no bare `except:` and no `except Exception` outside `cli/_shared.handle_exceptions`.
- No side effects at import time: no `mkdir`, subprocess calls or network access at module level.
- Never use `# type: ignore` to silence a real case. Narrow it (`isinstance`, explicit `None` check) and fail
  legibly. `cast` only states a type that holds at runtime but pyright can't infer (e.g. from an untyped library),
  with a comment saying why.
- A value from an untyped library (ansible-runner, passlib, parts of typer) gets its type where it enters, in the
  module that calls the library: a `cast` with its comment, or a type of our own built from it (`PlaybookResult`).
  An unknown type never spreads past that call: `reportUnknownMemberType` is off (`pyproject.toml` says why), so
  pyright doesn't flag an unknown attribute where it is read, only once it is assigned, passed or returned.
- Empty collections are annotated (`names: list[str] = []`), or strict reads them as unknown.
- A `match` over an enum needs no `assert_never` guard: strict checks that it is exhaustive.

## Structure

- Dependency direction is `cli → plan → contract → probe`, plus `cli → loader → contract`, `cli → repo`,
  `cli → scaffold → loader, contract, repo`, and `cli → state` and `plan → state`. `contract.py` must never import
  `loader.py`; `probe.py`, `repo.py` and `state.py` must never import the models. Every git call lives in `repo.py`.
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
- A check that calls a probe catches its `ProbeFailed`, passes it to `_skip_check` and returns: `validate` warns and
  goes on, `install` raises.
- Validators raise `PydanticCustomError(type, template, ctx)`, never a bare `ValueError`: a stable snake_case `type`,
  the offending data in `ctx` (never a secret), the message a template over it.
- Follow the config conventions in `docs/development/architecture.md` § Config contract (IEC sizes, `100%FREE`, hashes only).

## Exceptions and CLI

- Domain errors subclass `KeystoneException`. They never exit, print or prompt. Only `cli/` decides how the process
  ends.
- An exception takes the data of what went wrong as arguments, stores it as attributes and builds its own message;
  raisers never write the sentence.
- Several causes of one error are subclasses of a family base, not an enum or a flag. The base is never raised and
  has no `exit_code` of its own.
- One exit code per raised exception, in its family's range (listed in the `exceptions.py` docstring). Add it to the
  table in `tests/unit/test_exceptions.py`, which fails for any exception missing from it.
- A valid config that may not do what the user expects gets a warning, not an error: a `KeystoneWarning` subclass
  built like an exception (data in, own message), emitted with `warnings.warn(SomeWarning(...), stacklevel=1)` from the
  contract or `plan.py`. Domain code never prints it; the CLI does.
- `@app.command()` must sit **above** `@handle_exceptions`. Reversed, Typer registers the undecorated function and
  the handler never runs.
- `typer.Exit` subclasses `RuntimeError`, so `except (typer.Exit, typer.Abort): raise` must come before any broad
  handler, or clean exits get reported as errors.
- Unexpected exceptions print a full traceback (`console.print_exception()`), never a one-line summary, and exit
  with `ERROR_UNEXPECTED` (70). Never pass `show_locals=True`: frame locals may hold secrets.

## Ansible boundary

- `runner.py` is the only module that imports `ansible_runner`, and its objects never leave it: a run returns a
  `PlaybookResult`.
- `Plan.ansible_vars` is built by one method per role or play that reads it (`_setup_disks_vars`, `_boot_vars`…),
  merged by `_build_plan`. A new variable goes in the group of the role that reads it; one read by several plays
  goes in `_common_vars`. Keys stay flat, so any role can read any of them.
- Secrets go in `Plan.secrets`, never in `ansible_vars`, `extravars` or `envvars`: those end up on the command
  line and in runner artifacts. See `docs/development/architecture.md` § Secrets and ansible-runner.

## Tests

- pytest. Unit tests (`tests/unit/`) mock `probe` functions where they are imported; never touch real disks or
  system state. Only the integration tests (`tests/integration/`, marker `integration`) run keystone for real, in
  QEMU VMs.
- Every new validation rule or `plan` branch gets a test.
- Assert on data, not wording: exit codes, exception attributes, and `(loc, type, ctx)` of validation errors (via
  `tests.fixtures.validation_errors`). In CLI output, check the data the user needs (paths, commands, option names).
  Keep a sentence only when its wording is the feature (the wipe warning, a secret never shown).
- An unexpected keystone warning fails the test (`filterwarnings` in `pyproject.toml`). Check an expected one with
  `pytest.warns`, and its data with `tests.fixtures.warnings_of`; silence one that is beside the point with
  `pytest.mark.filterwarnings("ignore::...")` and a comment saying why.
- No negative asserts on prose (`"some sentence" not in output`): they pass silently once the text changes. Prove the
  same through the exit code or a mock instead.
