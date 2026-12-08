"""
Validate the config of a host in a config repo.
"""

from typing import Annotated

import typer

from keystone.contract import load_host
from keystone.repo import checkout

from ._shared import HostOption, RefOption, RepoArgument, bold_underline, handle_exceptions, print_success

app = typer.Typer(rich_markup_mode="rich")


# TODO(#32): Make `--host` optional and validate every host of the repo when it's omitted
@app.command()
@handle_exceptions
def validate(
    ctx: typer.Context,
    repo: RepoArgument,
    host: HostOption,
    ref: RefOption = None,
    schema_only: Annotated[bool, typer.Option("--schema-only", help="Skip semantic validation.")] = False,
) -> None:
    """
    Validate the config of a host in a config repo.

    A local repo is read as it is, uncommitted changes included, so a change can be checked before committing it.
    """
    console = ctx.obj.console

    with checkout(repo, ref) as path:
        load_host(path, host, schema_only)

    mode = " - (schema only)" if schema_only else ""
    source = f"{repo} at {ref}" if ref else repo

    # If fail to `load_host`, an exception will be raised and it'll be automatically
    # captured via `@handle_exceptions` - if gets to this point, config is valid
    print_success(f"Host {bold_underline(host)} in {bold_underline(source)} is valid{mode}", console=console)
