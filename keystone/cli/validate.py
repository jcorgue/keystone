"""
Validate the config of a host in a config repo.
"""

from typing import Annotated

import typer

from keystone.contract import load_host

from ._shared import HostOption, RepoArgument, bold_underline, handle_exceptions, print_success

app = typer.Typer(rich_markup_mode="rich")


# TODO(#32): Make `--host` optional and validate every host of the repo when it's omitted
@app.command()
@handle_exceptions
def validate(
    ctx: typer.Context,
    repo: RepoArgument,
    host: HostOption,
    schema_only: Annotated[bool, typer.Option("--schema-only", help="Skip semantic validation.")] = False,
) -> None:
    """
    Validate the config of a host in a config repo.
    """
    console = ctx.obj.console

    load_host(repo, host, schema_only)
    mode = " - (schema only)" if schema_only else ""

    # If fail to `load_host`, an exception will be raised and it'll be automatically
    # captured via `@handle_exceptions` - if gets to this point, config is valid
    print_success(f"Host {bold_underline(host)} in {bold_underline(str(repo))} is valid{mode}", console=console)
