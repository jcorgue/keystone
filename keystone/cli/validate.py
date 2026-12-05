"""
Validate the configuration file.
"""

from typing import Annotated

import typer

from keystone.contract import load_config_file

from ._shared import DEFAULT_CONFIG_FILE, ConfigFileOption, bold_underline, handle_exceptions, print_success

app = typer.Typer(rich_markup_mode="rich")


@app.command()
@handle_exceptions
def validate(
    ctx: typer.Context,
    config_file: ConfigFileOption = DEFAULT_CONFIG_FILE,
    schema_only: Annotated[bool, typer.Option("--schema-only", help="Skip semantic validation.")] = False,
) -> None:
    """
    Validate the configuration file.
    """
    console = ctx.obj.console

    load_config_file(config_file, schema_only)
    mode = " - (schema only)" if schema_only else ""

    # If fail to `load_config_file`, an exception will be raised and it'll be automatically
    # captured via `@handle_exceptions` - if gets to this point, config is valid
    print_success(f"File {bold_underline(str(config_file))} is valid{mode}", console=console)
