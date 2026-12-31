"""
Functions and logic shared across the CLI module.
"""

import warnings
from collections.abc import Callable
from functools import wraps
from typing import Annotated, Literal, TextIO

import click
import typer
from pydantic import ValidationError
from pydantic_core import ErrorDetails
from rich.console import Console, RenderableType
from rich.panel import Panel

from keystone.__version__ import __issues_url__, __version__
from keystone.exceptions import (
    ERROR_KEYBOARD_INTERRUPTED,
    ERROR_UNEXPECTED,
    ERROR_VALIDATION_ERROR,
    InvalidConfig,
    KeystoneException,
    KeystoneWarning,
)
from keystone.loader import COMMON_DIR, HOSTS_DIR

# ----------------------
# Constants
# ----------------------

REPO_DIR_NAME = "keystone-config"
"""Default directory name of a config repo: where `init` creates it, and where `install` clones a local one."""

_PanelType = Literal["info", "error", "warning", "result", "success"]
"""String literals representing valid panel types for rich panels."""

# ----------------------
# Arguments and options
# ----------------------


def refuse_common_host(value: str | None) -> str | None:
    """
    Check that a host isn't called `common`, the directory of `hosts/` with what every host shares (ADR-0002).

    Nothing else is checked, as the directory of an existing host can have any name. None, for an option that isn't
    given, is valid.

    Raises:
        click.BadParameter: If it is.
    """
    if value == COMMON_DIR:
        raise click.BadParameter(
            f"'{value}' can't be the name of a host: {HOSTS_DIR}/{COMMON_DIR} holds what every host shares"
        )
    return value


# A `str`, not a `Path`: `Path` would collapse the `//` of a URL. Typer doesn't check that it exists either:
# `repo.checkout` and `loader.load_host_config` report a missing or unusable repo.
RepoArgument = Annotated[str, typer.Argument(help="Path or https:// URL of the config repo.", show_default=False)]
"""Annotated alias used for the `<repo>` argument."""

RefOption = Annotated[
    str | None,
    typer.Option(
        "--ref",
        help="Branch, tag or commit to use. Default: the working tree of a local repo, the default branch of a URL.",
        show_default=False,
    ),
]
"""Annotated alias used for the `--ref` option."""

HostOption = Annotated[
    str, typer.Option("--host", help="Host to use: a directory under hosts/ in the repo.", callback=refuse_common_host)
]
"""Annotated alias used for the `--host` option."""

# ----------------------
# Helper functions
# ----------------------


def _print_panel(msg: RenderableType, panel_type: _PanelType, console: Console) -> None:
    """
    Generic function to print a rich.Panel with a given type. The type determines the style of the panel. The content
    is text with rich markup, or any rich renderable (a table, a group of them).
    """
    styles = {
        "info": ("Info", "white"),
        "error": ("[red]Error[/red]", "red"),
        "warning": ("[yellow]Warning[/yellow]", "yellow"),
        "result": ("[blue]Result[/blue]", "blue"),
        "success": ("[green]Success[/green]", "green"),
    }

    if panel_type not in styles:
        raise ValueError(f"Invalid panel type: {panel_type}")

    title, border_style = styles[panel_type]
    console.print(Panel.fit(msg, title=title, border_style=border_style, title_align="left"))


def print_info(msg: str, console: Console) -> None:
    """
    Print info in pretty format using `rich.Panel`.
    """
    _print_panel(msg, panel_type="info", console=console)


def print_success(msg: RenderableType, console: Console) -> None:
    """
    Print a success in pretty format using `rich.Panel`: text, or any rich renderable.
    """
    _print_panel(msg, panel_type="success", console=console)


def print_error(msg: str, console: Console) -> None:
    """
    Print error in pretty format using `rich.Panel`.
    """
    _print_panel(msg, panel_type="error", console=console)


def print_warning(msg: str, console: Console) -> None:
    """
    Print warning in pretty format using `rich.Panel`.
    """
    _print_panel(msg, panel_type="warning", console=console)


def _format_validation_errors(errors: list[ErrorDetails]) -> str:
    """
    Return the field-level problems Pydantic found (`ValidationError.errors()`), one location and message per problem.

    The message is Pydantic's, except for an unknown field: it may be a typo or need a newer keystone, so it says both
    and the installed version (ADR-0016).
    """
    lines = ""
    extra_forbidden_msg = f"Unknown field: a typo, or one from a keystone newer than {__version__}"
    for error in errors:
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        msg = extra_forbidden_msg if error["type"] == "extra_forbidden" else error["msg"]
        lines += f"\n  [bold]{location}[/]\n    {msg}"
    return lines


def _validation_errors_title(count: int) -> str:
    """
    Return the first line of a validation error panel, e.g. "2 validation errors".
    """
    return f"{count} validation {'error' if count == 1 else 'errors'}"


def print_validation_errors(err: ValidationError, console: Console) -> None:
    """
    Render a Pydantic ValidationError as a readable list of field-level problems.

    Args:
        err (ValidationError): The exception raised by a contract model's `model_validate`.
        console (Console): Rich Console used to print the errors.
    """
    print_error(_validation_errors_title(err.error_count()) + _format_validation_errors(err.errors()), console=console)


def print_invalid_config(err: InvalidConfig, console: Console, panel_type: _PanelType = "error") -> None:
    """
    Render the validation errors of several config files, grouped under each file's path.

    Args:
        err (InvalidConfig): The exception raised by `loader.load_host_config`.
        console (Console): Rich Console used to print the errors.
        panel_type (_PanelType): Style of the panel: an error by default, a warning when the errors don't stop the
            command.
    """
    count = sum(len(errors) for errors in err.errors.values())
    msg = _validation_errors_title(count)
    for file, errors in err.errors.items():
        msg += f"\n{bold_underline(file)}" + _format_validation_errors(errors)

    _print_panel(msg, panel_type=panel_type, console=console)


def bold_underline(s: str) -> str:
    """
    Return a bold underlined string ready to be printed with `rich.Console`.
    """
    return f"[b][u]{s}[/][/]"


# ----------------------
# Exception handling
# ----------------------


def _resolve_console() -> Console:
    """
    Get the shared stderr console from the active Click context.

    Falls back to a fresh Console if called before ctx.obj has been populated
    e.g. an exception raised inside the root callback itself, before it's had a
    chance to set ctx.obj.
    """
    ctx = click.get_current_context(silent=True)
    if ctx is not None and ctx.obj is not None:
        return ctx.obj.console_stderr
    return Console(stderr=True)


def handle_exceptions[**P](func: Callable[P, None]) -> Callable[P, None]:
    """
    Catch expected errors, render them, and exit with the matching status code.

    Unexpected exceptions are keystone bugs, not user errors, so their full traceback
    is printed rather than flattened into a one-line message. Locals are never shown:
    they may hold secrets such as the LUKS or Wi-Fi passphrase.
    """

    @wraps(func)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        console = _resolve_console()

        original = warnings.showwarning

        def _warning_handler(
            message: Warning | str,
            category: type[Warning],
            filename: str,
            lineno: int,
            file: TextIO | None = None,
            line: str | None = None,
        ) -> None:
            """
            Show keystone warnings as warning panels, on the command's console; pass any other warning to the handler
            that was in place.
            """
            if issubclass(category, KeystoneWarning):
                print_warning(f"{category.__name__}: {message}", console)
            else:
                original(message, category, filename, lineno, file, line)

        try:
            # Restored when the command ends, so the handler and the filter never outlive it
            with warnings.catch_warnings():
                warnings.simplefilter("always", KeystoneWarning)
                warnings.showwarning = _warning_handler
                func(*args, **kwargs)

        except InvalidConfig as e:
            print_invalid_config(e, console=console)
            raise typer.Exit(e.exit_code) from None

        except KeystoneException as e:
            print_error(e.msg, console=console)
            raise typer.Exit(e.exit_code) from None

        except ValidationError as e:
            print_validation_errors(e, console=console)
            raise typer.Exit(code=ERROR_VALIDATION_ERROR) from None

        except KeyboardInterrupt:
            console.print("\nOperation cancelled by user.")
            raise typer.Exit(ERROR_KEYBOARD_INTERRUPTED) from None

        except (typer.Exit, typer.Abort):
            raise

        except Exception:
            # show_locals stays False on purpose: frame locals may contain secrets.
            console.print_exception(show_locals=False, suppress=[typer, click])
            print_error(
                f"Unexpected error: this is a keystone bug. Please report it at {__issues_url__} "
                "with the traceback above.",
                console=console,
            )
            raise typer.Exit(ERROR_UNEXPECTED) from None

    return wrapper
