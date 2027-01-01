"""
Generate a config repo with one host: answers to a few questions plus what this machine reports.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, cast

import click
import typer
from pydantic import TypeAdapter, ValidationError
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from keystone.contract import DriversModeEnum, Hostname, SystemConfig, Username, VideoDrivers
from keystone.exceptions import InvalidConfig, MutuallyExclusiveOpts, NoDiskFound, RepoNotADirectory, RepoPathNotEmpty
from keystone.loader import CONFIG_FILE, HOSTS_DIR, MANIFEST_FILE, load_host_config
from keystone.probe import (
    Disk,
    current_keymap,
    current_timezone,
    disk_stable_path,
    is_archiso,
    keymap_exists,
    list_disks,
    timezone_exists,
)
from keystone.scaffold import RepoAnswers, create_repo, hash_password, write_manifest

from ._shared import (
    REPO_DIR_NAME,
    bold_underline,
    handle_exceptions,
    print_info,
    print_invalid_config,
    print_success,
    refuse_common_host,
)

app = typer.Typer(rich_markup_mode="rich")

_DEFAULT_PATH = Path(REPO_DIR_NAME)
_GIB = 1024**3


def _check_with[T](adapter: TypeAdapter[T]) -> Callable[[T], T]:
    """
    Return a check that validates a value with a contract type, so a bad prompt answer is asked again and a bad
    option value is rejected, with the reason.
    """

    def _check(value: T) -> T:
        try:
            return adapter.validate_python(value)
        except ValidationError as e:
            raise click.BadParameter(e.errors()[0]["msg"]) from e

    return _check


def _check_host(value: str | None) -> str | None:
    """
    Check the name of the host to create: a hostname, since it is the default one, but not the directory hosts share.
    None, for an option that isn't given, is valid.
    """
    host = _check_with(TypeAdapter[str | None](Hostname | None))(value)
    return refuse_common_host(host)


def _check_exists(exists: Callable[[str], bool], what: str) -> Callable[[str], str]:
    """
    Return a prompt check that accepts only values this machine knows, e.g. an existing timezone.
    """

    def _check(value: str) -> str:
        if not exists(value):
            raise click.BadParameter(f"{what} '{value}' does not exist on this machine")
        return value

    return _check


PathArgument = Annotated[
    Path | None,
    typer.Argument(
        help="Directory to create the repo in: a new or empty one. With --manifest-only, the existing repo.",
        show_default=f"{_DEFAULT_PATH}; with --manifest-only, the current directory",
    ),
]
"""Annotated alias used for the `[path]` argument."""

NewHostOption = Annotated[
    str | None,
    typer.Option(
        "--host",
        help="Host to create: its directory under hosts/, and the default hostname. Defaults to the hostname answer.",
        callback=_check_host,
    ),
]
"""Annotated alias used for the `--host` option of `init`: a name for a new host, checked like a hostname."""

ManifestOnlyOption = Annotated[
    bool, typer.Option("--manifest-only", help="Generate the manifest file (keystone.yml) only.")
]
"""Annotated alias used for the `--manifest-only` option."""


def _require_free_path(path: Path) -> None:
    """
    Refuse a path that exists and is not an empty directory: init never overwrites anything.

    Raises:
        RepoPathNotEmpty: If `path` is a file or a directory with content.
    """
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise RepoPathNotEmpty(path)


def _ask_disk(console: Console) -> str:
    """
    Show the disks of this machine and ask which one to install to, even when there is only one: it gets erased.

    Returns:
        The chosen disk's stable link, by-id or else by-path, so the config keeps naming the same disk (ADR-0012); its
            kernel name, e.g. `/dev/sda`, when udev made no stable link to it.

    Raises:
        NoDiskFound: If this machine has no disk to install to.
    """
    disks: list[Disk] = list_disks()
    if not disks:
        raise NoDiskFound()

    table = Table(title="Disks on this machine")
    for column in ("#", "Disk", "Size", "Model"):
        table.add_column(column)
    for number, disk in enumerate(disks, start=1):
        table.add_row(str(number), disk.path, f"{disk.size / _GIB:.1f} GiB", disk.model or "")
    console.print(table)

    # typer.prompt is untyped; with `click.IntRange` it returns an int in range, or asks again
    choice = cast(
        int,
        typer.prompt(
            "Number of the disk to install to (ALL ITS DATA IS ERASED on install)", type=click.IntRange(1, len(disks))
        ),
    )

    disk = disks[choice - 1].path
    return disk_stable_path(disk) or disk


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
    # Without `--host` the answer names the host too
    check_hostname: Callable[[str], str | None] = (
        _check_host if host is None else _check_with(TypeAdapter[str](Hostname))
    )
    hostname = typer.prompt("Hostname", default=host, value_proc=check_hostname)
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


def _manifest_only(path: Path, console: Console) -> None:
    """
    Write the manifest in an existing repo, leaving everything else in it as it is, and say what to do next.

    Args:
        path (Path): Root of the repo.
        console (Console): Console to print the result on.

    Raises:
        RepoNotADirectory: If `path` doesn't exist or is not a directory.
        ManifestAlreadyExists: If the repo already has a manifest.
    """
    if not path.is_dir():
        raise RepoNotADirectory(path)

    write_manifest(path)

    # The path is the user's: escaped, so a `[` in it is not taken for markup. Lines fit an 80-column console
    shown_path = escape(str(path))
    print_success(f"{bold_underline(MANIFEST_FILE)} created in {bold_underline(shown_path)}", console)
    print_info(
        f"[b]Next steps[/], in {shown_path}:\n"
        f"  1. Put the config of each host in {Path(HOSTS_DIR, '<host>', CONFIG_FILE)},\n"
        "     if it isn't there yet.\n"
        "  2. Check it:\n"
        f"     [b]keystone validate --schema-only --host <host> {shown_path}[/]\n"
        "  3. Commit every change: `install` only uses committed config.\n"
        f"     [b]git -C {shown_path} add {MANIFEST_FILE} {HOSTS_DIR}[/]\n"
        f"     [b]git -C {shown_path} commit -m '...'[/]",
        console,
    )


@app.command()
@handle_exceptions
def init(
    ctx: typer.Context,
    host: NewHostOption = None,
    path: PathArgument = None,
    manifest_only: ManifestOnlyOption = False,
) -> None:
    """
    Generate a config repo with one host, ready to install.

    Asks for what can't be detected (user, password, hostname, disk, timezone, keymap) and fills in the rest from
    this machine. On another machine the repo is a template to review. Only writes files: never touches a disk.

    With --manifest-only, it turns an existing repo into a config repo instead: it writes keystone.yml, asks nothing
    and commits nothing.
    """
    console = ctx.obj.console

    if host and manifest_only:
        raise MutuallyExclusiveOpts("--host", "--manifest-only")

    if path is None:
        path = Path.cwd() if manifest_only else _DEFAULT_PATH

    if manifest_only:
        _manifest_only(path, console)
        return

    _require_free_path(path)

    answers = _ask(host, console)
    create_repo(path, answers)

    host = answers.host
    print_success(f"Config repo for host {bold_underline(host)} created in {bold_underline(str(path))}", console)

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
        f"  1. Configure the partition plan and the rest of the system in\n"
        f"     {Path(HOSTS_DIR, host, CONFIG_FILE)}.\n"
        "     Encryption and Wi-Fi are off. To turn them on, set `enabled: true`\n"
        "     and export `KEYSTONE_LUKS_PASSPHRASE` or `KEYSTONE_WIFI_PSK`.\n"
        "  2. Commit every change: `install` only uses committed config.\n"
        f"     [b]git -C {shown_path} commit -am '...'[/]\n"
        "  3. Install:\n"
        f"     [b]keystone install --host {host} {shown_path}[/]",
        console,
    )
