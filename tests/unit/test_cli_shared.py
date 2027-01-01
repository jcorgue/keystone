"""
Suite of tests for the helpers shared by the CLI commands, `handle_exceptions` above all.
"""

import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import typer
from pydantic import BaseModel, ValidationError, field_validator, model_validator
from pydantic_core import PydanticCustomError
from rich.console import Console
from typer.testing import CliRunner

from keystone.cli import _shared
from keystone.cli._shared import (
    bold_underline,
    handle_exceptions,
    print_error,
    print_invalid_config,
    print_success,
    print_validation_errors,
    print_warning,
)
from keystone.exceptions import (
    ConfigFileNotFound,
    InstallationFailed,
    InvalidConfig,
    KeystoneException,
    KeystoneWarning,
    MutuallyExclusiveOpts,
)


class _SomeWarning(KeystoneWarning):
    """A keystone warning for the handler tests."""


# ----------------------
# Fixtures
# ----------------------


class _Model(BaseModel):
    """
    Small model used to produce real Pydantic validation errors.
    """

    name: str
    port: int

    @field_validator("name")
    @classmethod
    def no_spaces(cls, value: str) -> str:
        if " " in value:
            raise PydanticCustomError("spaces", "must not contain spaces")
        return value


def _validation_error(data: dict) -> ValidationError:
    """
    Return the ValidationError `_Model` raises for `data`.
    """
    try:
        _Model.model_validate(data)
    except ValidationError as e:
        return e
    raise AssertionError("data was valid")


@pytest.fixture
def console() -> Console:
    """
    Rich console that records its output instead of printing it.
    """
    return Console(record=True, width=200, color_system=None)


@pytest.fixture
def raising_app():
    """
    Typer app whose only command raises whatever the test passes, wrapped in `handle_exceptions`.

    It has no root callback, so `ctx.obj` is never set and the handler falls back to its own console.
    """

    def _make(exc: BaseException) -> typer.Typer:
        app = typer.Typer()

        @app.command()
        @handle_exceptions
        def boom() -> None:
            raise exc

        return app

    return _make


@pytest.fixture
def runner() -> CliRunner:
    """
    Typer CLI runner for invoking commands in tests.
    """
    return CliRunner()


# ----------------------
# Tests - printing helpers
# ----------------------


@pytest.mark.parametrize(
    "print_panel, title", [(print_success, "Success"), (print_error, "Error"), (print_warning, "Warning")]
)
def test_print_titled_panel(console, print_panel, title):
    """
    Test that the success and error panels show their title and message.
    """
    print_panel("The message", console=console)
    output = console.export_text()

    assert title in output
    assert "The message" in output


@pytest.mark.parametrize("panel_type", ["info", "error", "warning", "result", "success"])
def test_print_panel_types(console, panel_type):
    """
    Test that every panel type renders.
    """
    _shared._print_panel("message", panel_type, console=console)
    assert "message" in console.export_text()


def test_print_panel_rejects_unknown_type(console):
    """
    Test that an unknown panel type raises instead of printing an unstyled panel.
    """
    with pytest.raises(ValueError, match="fancy"):
        _shared._print_panel("message", cast(Any, "fancy"), console=console)


def test_bold_underline():
    """
    Test the rich markup for bold underlined text.
    """
    assert bold_underline("config.yml") == "[b][u]config.yml[/][/]"


# ----------------------
# Tests - print_validation_errors
# ----------------------


def test_print_validation_errors_single(console):
    """
    Test that a single error is counted in singular and shows its field and message.
    """
    print_validation_errors(_validation_error({"name": "a b", "port": 22}), console=console)
    output = console.export_text()

    assert "1 validation error " in output  # Singular, followed by the panel border
    assert "name" in output
    assert "must not contain spaces" in output


def test_print_validation_errors_multiple(console):
    """
    Test that several errors are counted in plural and every field is listed.
    """
    print_validation_errors(_validation_error({"name": "a b", "port": "x"}), console=console)
    output = console.export_text()

    assert "2 validation errors" in output
    assert "name" in output
    assert "port" in output


def test_print_validation_errors_nested_location(console):
    """
    Test that nested locations are joined with dots, e.g. `storage.partitions.root`.
    """

    class Outer(BaseModel):
        inner: _Model

    try:
        Outer.model_validate({"inner": {"name": "ok", "port": "x"}})
    except ValidationError as e:
        print_validation_errors(e, console=console)

    assert "inner.port" in console.export_text()


def test_print_validation_errors_root_location(console):
    """
    Test that an error without location, raised by a model validator on the root model, shows as `<root>`.
    """

    class Checked(BaseModel):
        a: int

        @model_validator(mode="after")
        def fail(self) -> "Checked":
            raise PydanticCustomError("root", "root problem")

    try:
        Checked.model_validate({"a": 1})
    except ValidationError as e:
        print_validation_errors(e, console=console)

    output = console.export_text()
    assert "<root>" in output
    assert "root problem" in output


def test_print_invalid_config_groups_per_file(console):
    """
    Test that the errors of several files are counted together and listed under each file, in order.
    """
    err = InvalidConfig(
        {
            "hosts/a/storage.yml": _validation_error({"name": "a b", "port": 22}).errors(),
            "hosts/a/config.yml": _validation_error({"name": "ok", "port": "x"}).errors(),
        }
    )
    print_invalid_config(err, console=console)
    lines = [line.strip("│ ") for line in console.export_text().splitlines()]

    assert "2 validation errors" in lines
    storage, config = lines.index("hosts/a/storage.yml"), lines.index("hosts/a/config.yml")
    assert lines[storage + 1 : config] == ["name", "must not contain spaces"]
    assert lines[config + 1] == "port"


# ----------------------
# Tests - _resolve_console
# ----------------------


def test_resolve_console_without_context():
    """
    Test that outside any Click context a fresh stderr console is returned.
    """
    console = _shared._resolve_console()
    assert console.stderr is True


def test_resolve_console_uses_context_object(monkeypatch):
    """
    Test that the stderr console stored in `ctx.obj` is preferred.
    """
    shared_console = Console(stderr=True)
    fake_ctx = SimpleNamespace(obj=SimpleNamespace(console_stderr=shared_console))
    monkeypatch.setattr(_shared.click, "get_current_context", lambda silent: fake_ctx)

    assert _shared._resolve_console() is shared_console


def test_resolve_console_context_without_object(monkeypatch):
    """
    Test that a context whose object isn't set yet still gets a stderr console.
    """
    monkeypatch.setattr(_shared.click, "get_current_context", lambda silent: SimpleNamespace(obj=None))
    assert _shared._resolve_console().stderr is True


# ----------------------
# Tests - handle_exceptions
# ----------------------


def test_handle_exceptions_success(runner):
    """
    Test that a command that doesn't raise exits with 0.
    """
    app = typer.Typer()

    @app.command()
    @handle_exceptions
    def ok() -> None:
        print("done")

    result = runner.invoke(app, [])

    assert result.exit_code == 0
    assert "done" in result.output


@pytest.mark.parametrize(
    "exc",
    [
        ConfigFileNotFound(Path("missing")),
        InstallationFailed("failed", 2),
        MutuallyExclusiveOpts("--from", "--skip-role"),
        KeystoneException("x"),
    ],
)
def test_handle_exceptions_keystone_exception(runner, raising_app, exc):
    """
    Test that a keystone error prints its message to stderr and exits with its own code, without a traceback.
    """
    result = runner.invoke(raising_app(exc), [])

    assert result.exit_code == exc.exit_code
    assert exc.msg in result.stderr
    assert "Traceback" not in result.output


def test_handle_exceptions_validation_error(runner, raising_app):
    """
    Test that a validation error prints the field-level problems and exits with 30.
    """
    result = runner.invoke(raising_app(_validation_error({"name": "a b", "port": 1})), [])

    assert result.exit_code == 30
    assert "must not contain spaces" in result.stderr


def test_handle_exceptions_invalid_config(runner, raising_app):
    """
    Test that invalid config files print their problems grouped per file, not the one-line summary, and exit with 30.
    """
    err = InvalidConfig({"hosts/a/config.yml": _validation_error({"name": "a b", "port": 1}).errors()})
    result = runner.invoke(raising_app(err), [])

    assert result.exit_code == 30
    assert "hosts/a/config.yml" in result.stderr
    assert "must not contain spaces" in result.stderr
    assert "InvalidConfig:" not in result.stderr


def test_handle_exceptions_keyboard_interrupt(runner, raising_app):
    """
    Test that Ctrl-C prints a short notice and exits with 130.
    """
    result = runner.invoke(raising_app(KeyboardInterrupt()), [])

    assert result.exit_code == 130
    assert result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("exc, exit_code", [(typer.Exit(0), 0), (typer.Exit(5), 5), (typer.Abort(), 1)])
def test_handle_exceptions_passes_clean_exits(runner, raising_app, exc, exit_code):
    """
    Test that `typer.Exit` and `typer.Abort` pass through untouched, not reported as unexpected errors.
    """
    result = runner.invoke(raising_app(exc), [])

    assert result.exit_code == exit_code


def test_handle_exceptions_unexpected_error(runner, raising_app):
    """
    Test that an unexpected error prints its full traceback and where to report it, and exits with 70.
    """
    result = runner.invoke(raising_app(RuntimeError("kaboom")), [])

    assert result.exit_code == 70
    assert "Traceback" in result.stderr
    assert "RuntimeError: kaboom" in result.stderr
    assert "https://github.com/jcorgue/keystone/issues" in result.stderr


def test_handle_exceptions_never_shows_locals(runner):
    """
    Test that the traceback never prints local variables, which may hold secrets.
    """
    app = typer.Typer()

    @app.command()
    @handle_exceptions
    def leaky() -> None:
        # Built at runtime: rich prints the source lines of each frame, so a literal would show up anyway
        _passphrase = "-".join(["super", "secret", "passphrase"])  # Unused: must not appear in the output
        raise RuntimeError("boom")

    result = runner.invoke(app, [])

    assert result.exit_code == 70
    assert "super-secret-passphrase" not in result.output


def test_handle_exceptions_keeps_function_metadata():
    """
    Test that the wrapper keeps the command's name and docstring, which Typer uses for help.
    """

    @handle_exceptions
    def documented() -> None:
        """Command help."""

    assert documented.__name__ == "documented"
    assert documented.__doc__ == "Command help."


# ----------------------
# Tests - handle_exceptions: warnings
# ----------------------


def _warning_app(*emitted: Warning) -> typer.Typer:
    """
    Typer app whose only command emits the given warnings, in order, wrapped in `handle_exceptions`.
    """
    app = typer.Typer()

    @app.command()
    @handle_exceptions
    def warn() -> None:
        for warning in emitted:
            warnings.warn(warning, stacklevel=1)

    return app


def test_handle_exceptions_shows_keystone_warnings(runner):
    """
    Test that a keystone warning is shown as a panel on stderr, with its class name, and doesn't stop the command.
    """
    result = runner.invoke(_warning_app(_SomeWarning("mind the gap")), [])

    assert result.exit_code == 0
    assert "Warning" in result.stderr
    assert "_SomeWarning: mind the gap" in result.stderr


def test_handle_exceptions_shows_repeated_warnings(runner):
    """
    Test that the same warning emitted twice is shown twice: Python's default filter would show it only once.
    """
    result = runner.invoke(_warning_app(_SomeWarning("again"), _SomeWarning("again")), [])

    assert result.stderr.count("_SomeWarning: again") == 2


def test_handle_exceptions_passes_other_warnings_on(runner):
    """
    Test that a warning keystone didn't emit goes to the handler that was in place, not to a keystone panel, and that
    the command's handler doesn't outlive it.
    """
    before = warnings.showwarning

    with pytest.warns(DeprecationWarning, match="old api"):
        result = runner.invoke(_warning_app(DeprecationWarning("old api")), [])

    assert result.exit_code == 0
    assert "old api" not in result.stderr
    assert warnings.showwarning is before
