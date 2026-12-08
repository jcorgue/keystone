"""
Validate the configuration files.
"""

from typing import Annotated

import typer

from keystone.contract import InstallSpec, SystemSpec, load_spec_file

from ._shared import (
    DEFAULT_INSTALL_FILE,
    DEFAULT_SYSTEM_FILE,
    InstallFileOption,
    SystemFileOption,
    bold_underline,
    handle_exceptions,
    print_success,
)

app = typer.Typer(rich_markup_mode="rich")


@app.command()
@handle_exceptions
def validate(
    ctx: typer.Context,
    install_file: InstallFileOption = DEFAULT_INSTALL_FILE,
    system_file: SystemFileOption = DEFAULT_SYSTEM_FILE,
    schema_only: Annotated[bool, typer.Option("--schema-only", help="Skip semantic validation.")] = False,
) -> None:
    """
    Validate the configuration files.
    """
    console = ctx.obj.console

    load_spec_file(install_file, InstallSpec, schema_only)
    load_spec_file(system_file, SystemSpec, schema_only)
    mode = " - (schema only)" if schema_only else ""

    # If fail to `load_spec_file`, an exception will be raised and it'll be automatically
    # captured via `@handle_exceptions` - if gets to this point, config is valid
    files = f"{bold_underline(str(install_file))} and {bold_underline(str(system_file))}"
    print_success(f"Files {files} are valid{mode}", console=console)
