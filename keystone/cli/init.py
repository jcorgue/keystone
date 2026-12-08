"""
Generate a config repo with one host: answers to a few questions plus what this machine reports.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import click
import typer
from pydantic import TypeAdapter, ValidationError
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from keystone.contract import (
    HOSTS_DIR,
    INSTALL_FILE,
    SYSTEM_FILE,
    DriversModeEnum,
    Hostname,
    InstallSpec,
    SystemConfig,
    Username,
    VideoDrivers,
    load_host_config,
)
from keystone.exceptions import InvalidConfig, NoDiskFound, RepoPathNotEmpty
from keystone.probe import (
    Disk,
    current_keymap,
    current_timezone,
    is_archiso,
    keymap_exists,
    list_disks,
    timezone_exists,
)
from keystone.scaffold import RepoAnswers, create_repo, hash_password

from ._shared import REPO_DIR_NAME, bold_underline, handle_exceptions, print_info, print_invalid_config, print_success

app = typer.Typer(rich_markup_mode="rich")

_DEFAULT_PATH = Path(REPO_DIR_NAME)
_GIB = 1024**3


def _check_with(adapter: TypeAdapter[str]) -> Callable[[str], str]:
    """
    Return a prompt check that validates an answer with a contract type, so a bad answer is asked again with the
    reason.
    """

    def _check(value: str) -> str:
        try:
            return adapter.validate_python(value)
        except ValidationError as e:
            raise click.BadParameter(e.errors()[0]["msg"].removeprefix("Value error, ")) from e

    return _check


PathArgument = Annotated[Path, typer.Argument(help="Directory to create the repo in. Must not exist, or be empty.")]
"""Annotated alias used for the `[path]` argument."""

_check_hostname = _check_with(TypeAdapter(Hostname))


def _check_host(value: str | None) -> str | None:
    """
    Check `--host` like a hostname, when given: without it the host is named after the hostname answer.
    """
    return None if value is None else _check_hostname(value)


NewHostOption = Annotated[
    str | None,
    typer.Option(
        "--host",
        help="Host to create: its directory under hosts/, and the default hostname. Defaults to the hostname answer.",
        callback=_check_host,
    ),
]
"""Annotated alias used for the `--host` option of `init`: a name for a new host, checked like a hostname."""


def _check_exists(exists: Callable[[str], bool], what: str) -> Callable[[str], str]:
    """
    Return a prompt check that accepts only values this machine knows, e.g. an existing timezone.
    """

    def _check(value: str) -> str:
        if not exists(value):
            raise click.BadParameter(f"{what} '{value}' does not exist on this machine")
        return value

    return _check


def _require_free_path(path: Path) -> None:
    """
    Refuse a path that exists and is not an empty directory: init never overwrites anything.

    Raises:
        RepoPathNotEmpty: If `path` is a file or a directory with content.
    """
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise RepoPathNotEmpty(f"'{path}' already exists and is not an empty directory: choose another path")


def _ask_disk(console: Console) -> str:
    """
    Show the disks of this machine and ask which one to install to, even when there is only one: it gets erased.

    Raises:
        NoDiskFound: If this machine has no disk to install to.
    """
    disks: list[Disk] = list_disks()
    if not disks:
        raise NoDiskFound("No disk found on this machine to install to")

    table = Table(title="Disks on this machine")
    for column in ("#", "Disk", "Size", "Model"):
        table.add_column(column)
    for number, disk in enumerate(disks, start=1):
        table.add_row(str(number), disk.path, f"{disk.size / _GIB:.1f} GiB", disk.model or "")
    console.print(table)

    choice = typer.prompt(
        "Number of the disk to install to (ALL ITS DATA IS ERASED on install)", type=click.IntRange(1, len(disks))
    )
    return disks[choice - 1].path


def _video_mode() -> DriversModeEnum:
    """
    Return `auto` when keystone can pick the drivers of this machine's GPU, `none` otherwise (no GPU, a legacy
    NVIDIA one): the same check `validate` runs.
    """
    try:
        VideoDrivers.model_validate({"mode": DriversModeEnum.AUTO})
    except ValidationError:
        return DriversModeEnum.NONE
    return DriversModeEnum.AUTO


def _ask(host: str | None, console: Console) -> RepoAnswers:
    """
    Ask what can't be detected and detect the rest. Each answer is checked as it is given. Without a `host`, the host
    is named after the hostname.
    """
    user = typer.prompt("Main username (your login on this machine)", value_proc=_check_with(TypeAdapter(Username)))
    # The plaintext only lives here: it is hashed at once and never stored, logged or passed to another process
    password_hash = hash_password(typer.prompt("Password", hide_input=True, confirmation_prompt=True))
    hostname = typer.prompt("Hostname", default=host, value_proc=_check_hostname)
    disk = _ask_disk(console)
    time_region = typer.prompt(
        "Timezone",
        default=current_timezone() or SystemConfig.model_fields["time_region"].default,
        value_proc=_check_exists(timezone_exists, "Timezone"),
    )
    keymap = typer.prompt(
        "Console keymap",
        default=current_keymap() or SystemConfig.model_fields["keymap"].default,
        value_proc=_check_exists(keymap_exists, "Keymap"),
    )
    return RepoAnswers(
        host=host or hostname,
        disk=disk,
        hostname=hostname,
        user=user,
        password_hash=password_hash,
        time_region=time_region,
        keymap=keymap,
        video_mode=_video_mode(),
    )


def _print_disk_plan(install: InstallSpec, console: Console) -> None:
    """
    Show how the disk will be partitioned.
    """
    disks = install.disks
    encryption = "encrypted" if disks.encryption.enabled else "not encrypted"
    console.print(f"\nDisk plan for [b]{disks.disk}[/] ({disks.layout.value}, {encryption}):")
    table = Table()
    for column in ("Partition", "Size", "Mount point"):
        table.add_column(column)
    mount_points = {"boot": "/boot", "swap": "[SWAP]", "root": "/", "var": "/var", "home": "/home"}
    for name, size in disks.partitions.model_dump().items():
        if size is not None:
            table.add_row(name, size, mount_points[name])
    console.print(table)


@app.command()
@handle_exceptions
def init(ctx: typer.Context, host: NewHostOption = None, path: PathArgument = _DEFAULT_PATH) -> None:
    """
    Generate a config repo with one host, ready to install.

    Asks for what can't be detected (user, password, hostname, disk, timezone, keymap) and fills in the rest from
    this machine. On another machine the repo is a template to review. Only writes files: never touches a disk.
    """
    console = ctx.obj.console

    _require_free_path(path)

    answers = _ask(host, console)
    create_repo(path, answers)

    host = answers.host
    host_dir = Path(HOSTS_DIR, host)
    install, _ = load_host_config(path, host, schema_only=True)
    print_success(f"Config repo for host {bold_underline(host)} created in {bold_underline(str(path))}", console)
    _print_disk_plan(install, console)

    # On the live ISO the repo describes this machine, so check it against it: a warning, since it can be edited
    if is_archiso():
        try:
            load_host_config(path, host)
        except InvalidConfig as e:
            print_invalid_config(e, console, panel_type="warning")

    # The path is the user's: escaped, so a `[` in it is not taken for markup. Lines fit an 80-column console
    shown_path = escape(str(path))
    print_info(
        f"[b]Next steps[/], in {shown_path}:\n"
        f"  1. Review {host_dir / INSTALL_FILE} (disk and partitions)\n"
        f"     and {host_dir / SYSTEM_FILE}.\n"
        "     Encryption and Wi-Fi are off. To turn them on, set `enabled: true`\n"
        "     and export KEYSTONE_LUKS_PASSPHRASE or KEYSTONE_WIFI_PSK.\n"
        "  2. Commit every change: install only uses committed config.\n"
        f"     git -C {shown_path} commit -am '...'\n"
        "  3. Install:\n"
        f"     keystone install --host {host} {shown_path}",
        console,
    )
