"""
Main entrypoint for the CLI application: the root Typer app, `--version` and the subcommands.
"""

from dataclasses import dataclass
from typing import Annotated

import typer
from rich.console import Console

from keystone.__version__ import __title__, __version__
from keystone.contract import CONFIG_SCHEMA_VERSION

from .init import app as init_app
from .install import app as install_app
from .validate import app as validate_app

app = typer.Typer(rich_markup_mode="rich", no_args_is_help=True)
app.add_typer(init_app)
app.add_typer(validate_app)
app.add_typer(install_app)

console = Console()
console_stderr = Console(stderr=True)


@dataclass
class _AppContext:
    """
    Dataclass object that contains all the instances needed for the subcommands.
    """

    console: Console
    console_stderr: Console


def _version_callback(value: bool | None, ctx: typer.Context) -> None:
    """
    Callback function to show the program's version and exit.
    """
    if ctx.resilient_parsing:
        return

    if value:
        console.print(f"{__title__} v{__version__} (config schema {CONFIG_SCHEMA_VERSION})", highlight=False)
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    version: Annotated[
        bool | None,
        typer.Option(
            "--version",
            help="Show program version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = None,
) -> None:
    """
    Automatic installation of Arch Linux using Ansible as backend tool.
    """
    ctx.obj = _AppContext(console=console, console_stderr=console_stderr)
