"""
Install Arch Linux from the config of a host in a config repo.
"""

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console, Group
from rich.markup import escape
from rich.table import Table
from rich.text import Text

from keystone.__version__ import __version__
from keystone.contract import InstallSpec, MachineConfig, SystemSpec
from keystone.exceptions import (
    CloneToRemoteRepo,
    InstallationFailed,
    InstalledDiskUnidentified,
    KeystonePackageMissing,
    KeystonePackageVersionMismatch,
    MutuallyExclusiveOpts,
    NotArchISOEnvironment,
    UncommittedChanges,
)
from keystone.loader import HOSTS_DIR, MANIFEST_FILE, load_host_config
from keystone.plan import SYSTEM_ROOT, Plan
from keystone.probe import KEYSTONE_PACKAGE, disk_ptuuid, disk_setup_done, disk_stable_path, is_archiso, package_version
from keystone.repo import checkout, head_commit, head_ref, is_remote, uncommitted_paths
from keystone.runner import run_install
from keystone.state import InstalledDisk, InstallRecord, State

from ._shared import REPO_DIR_NAME, HostOption, RefOption, RepoArgument, handle_exceptions, print_success


class _Role(StrEnum):
    """
    Valid installation roles, in execution order.
    """

    SETUP_DISKS = "setup_disks"
    PACSTRAP = "pacstrap"
    SYSTEM = "system"
    NETWORK = "network"
    PACKAGES = "packages"
    DESKTOP = "desktop"
    SECURITY = "security"
    BOOT = "boot"


_ROLE_ORDER: list[_Role] = list(_Role)
"""List with all the roles in execution order."""

_SHORT_COMMIT_LENGTH = 12
"""Characters of a commit's hash the install summary shows, as `git log --abbrev=12` would."""

_HOME_DIR = Path("/home")
"""Parent of the user's home on the installed system, where a local repo is cloned by default."""

app = typer.Typer(rich_markup_mode="rich")


def _check_clone_to(value: Path | None) -> Path | None:
    """
    Accept only an absolute `--clone-to`: it names a path on the installed system, not one relative to the ISO.
    """
    if value is not None and not value.is_absolute():
        raise typer.BadParameter(f"'{value}' must be an absolute path on the installed system")
    return value


CloneToOption = Annotated[
    Path | None,
    typer.Option(
        "--clone-to",
        help="Where to clone a local repo on the installed system: the user's working copy, which machine.yml points "
        "to. Not for a URL, which gets no working copy.",
        show_default=f"{_HOME_DIR}/<user>/{REPO_DIR_NAME}",
        callback=_check_clone_to,
    ),
]
"""Annotated alias used for the `--clone-to` option of `install`."""


def _roles_before(role: _Role) -> list[_Role]:
    """
    Return all roles preceding the given role in installation order.
    """
    return _ROLE_ORDER[: _ROLE_ORDER.index(role)]


def _require_committed_repo(repo: Path) -> None:
    """
    Refuse a repo whose config differs from its last commit.

    The installed system must match one commit of the repo, the one its working copy and mirror will hold
    (ADR-0008, ADR-0009). Otherwise the first `apply` would undo the uncommitted edits.

    Raises:
        RepoNotGitRoot: If `repo` is not the root of a git repository.
        GitFailed: If git can't read it.
        UncommittedChanges: If `keystone.yml` or anything under `hosts/` is not committed.
    """
    uncommitted = uncommitted_paths(repo, [MANIFEST_FILE, HOSTS_DIR])
    if uncommitted:
        raise UncommittedChanges(repo, uncommitted)


def _require_keystone_package() -> None:
    """
    Refuse to install without the package `bootstrap.sh` built for the running keystone.

    The last play installs it on the target, whatever roles run, so the installed system gets the keystone that
    installed it (https://github.com/jcorgue/keystone/issues/48).

    Raises:
        KeystonePackageMissing: If there is no package at `KEYSTONE_PACKAGE`.
        KeystonePackageVersionMismatch: If the package isn't the running keystone's version.
        ProbeFailed: If the package can't be read.
    """
    version = package_version(KEYSTONE_PACKAGE)
    if version is None:
        raise KeystonePackageMissing(KEYSTONE_PACKAGE)
    if version != __version__:
        raise KeystonePackageVersionMismatch(KEYSTONE_PACKAGE, version, __version__)


def _write_state(install_spec: InstallSpec, system_spec: SystemSpec, plan: Plan, commit: str) -> None:
    """
    Write the first state of the installed system under the target's root, still mounted: what the install decided
    (the snapshot, the disk's identity, the user) and generation 1 (ADR-0011, ADR-0012).

    Args:
        install_spec: The install config that was installed.
        system_spec: The system config that was applied.
        plan: The plan of the run, whose `managed` the generation records.
        commit: The full commit of the config repo that was installed.

    Raises:
        InstalledDiskUnidentified: If the disk has no partition table identifier to record.
        StateNotWritten: If the state file can't be written.
    """
    disk = install_spec.storage.disk
    ptuuid = disk_ptuuid(disk)
    if ptuuid is None:
        raise InstalledDiskUnidentified(disk)

    install = InstallRecord(
        snapshot=install_spec.snapshot(),
        disk=InstalledDisk(ptuuid=ptuuid, stable_path=disk_stable_path(disk) or disk),
        user=system_spec.system.user.name,
    )
    State.new(install, plan.managed, commit).write(SYSTEM_ROOT)


def _resume_command(repo: str, host: str, ref: str | None, clone_to: Path | None, role: str | None) -> list[str] | None:
    """
    Build the `install` command that resumes a failed run from the role it stopped in: the same repo, host, `--ref` and
    `--clone-to`, plus `--from`. The options that are the user's choice for each run (`--quiet`, `--no-confirm`) are
    left out, and so is `--force-wipe`: resuming from a role never wipes the disk again.

    Returns:
        list[str] | None: The command's arguments; None when there is no role to resume from: the task that failed is
            outside a role, or in one `--from` doesn't take.
    """
    if role not in {r.value for r in _Role}:
        return None
    command = ["keystone", "install", "--host", host]
    if ref is not None:
        command += ["--ref", ref]
    if clone_to is not None:
        command += ["--clone-to", str(clone_to)]
    return [*command, "--from", str(role), repo]


def _print_summary(
    console: Console, host: str, install_spec: InstallSpec, user: str, machine: MachineConfig, commit: str, remote: bool
) -> None:
    """
    Print what was installed, and what to do next.

    Args:
        console: Where to print it.
        host: The host of the config repo that was installed.
        install_spec: The install config that was installed.
        user: The user created on the installed system.
        machine: What the installed system follows: a working copy cloned from a local repo, or the repo's URL.
        commit: The full commit of the config repo that was installed.
        remote: Whether the repo was a URL, which the machine follows directly.
    """
    storage = install_spec.storage
    layout = f"{storage.layout}, encrypted" if storage.encryption.enabled else str(storage.layout)

    table = Table(show_header=False, box=None, padding=(0, 2, 0, 0))
    table.add_column(style="bold")
    table.add_column()
    rows = [
        ("Host", host),
        ("Disk", storage.disk),
        ("Layout", layout),
        ("User", user),
        ("Commit", f"{commit[:_SHORT_COMMIT_LENGTH]} ({machine.ref})"),
        ("Follows" if remote else "Config", machine.repo),
    ]
    for name, value in rows:
        # Text, not markup: a path or a URL may hold brackets, which rich would read as tags
        table.add_row(name, Text(value))

    steps = (
        "\n[bold]Next steps[/]\n"
        "  1. Remove the installation medium.\n"
        "  2. Reboot: [bold]reboot[/]\n"
        f"  3. Log in as [bold]{escape(user)}[/]."
    )
    print_success(Group("Installation complete\n", table, steps), console)


@app.command()
@handle_exceptions
def install(
    ctx: typer.Context,
    repo: RepoArgument,
    host: HostOption,
    ref: RefOption = None,
    clone_to: CloneToOption = None,
    no_confirm: Annotated[bool, typer.Option("--no-confirm", help="Avoid prompting for any confirmation.")] = False,
    quiet: Annotated[bool, typer.Option("--quiet", help="Don't print Ansible installation progress.")] = False,
    force_wipe: Annotated[
        bool, typer.Option("--force-wipe", help="Force disk wipe even if a previous setup is detected.")
    ] = False,
    from_role: Annotated[
        _Role | None,
        typer.Option("--from", help="Run installation from a specific role, skipping all preceding ones."),
    ] = None,
    skip_roles: Annotated[
        list[_Role] | None,
        typer.Option("--skip-role", help="Skip specific roles. Can be used multiple times."),
    ] = None,
) -> None:
    """
    Install Arch Linux from the config of a host in a config repo.

    Once the run succeeds, it records what it installed in /var/lib/keystone/state.json on the new system, which
    keystone apply needs, and prints a summary and the next steps. A failed run records nothing, and names the role
    it stopped in with the --from command that resumes from it.
    """
    # Reject invalid option combinations before anything else, including the confirmation prompt
    if from_role and skip_roles:
        raise MutuallyExclusiveOpts("--from", "--skip-role")

    remote = is_remote(repo)
    if remote and clone_to is not None:
        raise CloneToRemoteRepo()

    if not is_archiso():
        raise NotArchISOEnvironment()

    # The specs hold everything the install needs, so a temporary clone is only needed while loading them. The
    # working copy is cloned later from the repo itself, which stays on the ISO for the whole install.
    with checkout(repo, ref) as path:
        # Validation errors come first: they are what the user has to fix before committing
        install_spec, system_spec = load_host_config(path, host)

        # A clone is one commit by construction; a local working tree must match its last commit
        if ref is None and not remote:
            _require_committed_repo(path)

        # The state records the exact commit installed; the machine follows the ref, a branch when HEAD was on one
        commit_sha = head_commit(path)
        followed_ref = ref if ref is not None else head_ref(path)

    # What the installed system follows (ADR-0008, ADR-0009): a URL as given; a local repo through the working copy
    # cloned from it, since the repo on the ISO is gone after reboot. Without `--ref`, the point HEAD is at.
    if remote:
        machine = MachineConfig(repo=repo, ref=followed_ref, host=host)
        clone_from = None
    else:
        working_copy = clone_to or _HOME_DIR / system_spec.system.user.name / REPO_DIR_NAME
        machine = MachineConfig(repo=str(working_copy), ref=followed_ref, host=host)
        # Absolute, as Ansible doesn't run from the directory the user gave a relative path from
        clone_from = Path(repo).resolve()

    skipped = _roles_before(from_role) if from_role else (skip_roles or [])
    disk = install_spec.storage.disk

    # Decided here only: the `setup_disks` role wipes the disk when told to
    wipe_disk = _Role.SETUP_DISKS not in skipped and (force_wipe or not disk_setup_done())

    _require_keystone_package()

    # Ask user for confirmation before touching anything. Only warn about data loss when the disk will be wiped.
    if not no_confirm:
        if wipe_disk:
            prompt = f"WARNING! All the data in '{disk}' will be erased. Are you sure you want to proceed?"
        elif _Role.SETUP_DISKS in skipped:
            prompt = f"Disk setup is skipped, '{disk}' will be used as it is. Continue?"
        else:
            prompt = (
                f"'{disk}' is already partitioned from an earlier run, so partitioning will be skipped "
                "(use --force-wipe for a full reinstall). Continue?"
            )
        typer.confirm(prompt, abort=True)

    plan = Plan(install_spec, system_spec, machine, clone_from)
    result = run_install(plan, quiet=quiet, skip_tags=[r.value for r in skipped] or None, wipe_disk=wipe_disk)

    if not result.succeeded:
        raise InstallationFailed(
            result.status,
            result.rc,
            result.failed_role,
            result.failed_task,
            _resume_command(repo, host, ref, clone_to, result.failed_role),
        )

    # Only a successful run is recorded (ADR-0011)
    _write_state(install_spec, system_spec, plan, commit_sha)
    _print_summary(ctx.obj.console, host, install_spec, system_spec.system.user.name, machine, commit_sha, remote)
