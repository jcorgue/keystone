"""
Install Arch Linux from the config of a host in a config repo.
"""

# TODO: Improve error message when installation fails
# TODO: Add `--dry-run` mode
# TODO: Print a summary after installation finished depending on failure of success.
#       If failure, indicate the user what to solve and how to re-run, if success,
#       print a little summary of the installation

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from keystone.contract import HOSTS_DIR, MANIFEST_FILE, MachineConfig, load_host_config
from keystone.exceptions import (
    InstallationFailed,
    MutuallyExclusiveOpts,
    NotArchISOEnvironment,
    UncommittedChanges,
)
from keystone.plan import Plan
from keystone.probe import disk_setup_done, is_archiso
from keystone.repo import checkout, head_ref, is_remote, uncommitted_paths
from keystone.runner import run_install

from ._shared import HostOption, RefOption, RepoArgument, handle_exceptions


class _Role(StrEnum):
    """
    Valid installation roles, in execution order.
    """

    SETUP_DISKS = "setup_disks"
    BASE_SYSTEM = "base_system"
    BOOT = "boot"
    SYSTEM_SETUP = "system_setup"


_ROLE_ORDER: list[_Role] = list(_Role)
"""List with all the roles in execution order."""

app = typer.Typer(rich_markup_mode="rich")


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
        InvalidRepo: If `repo` is not the root of a git repository, or git can't read it.
        UncommittedChanges: If `keystone.yml` or anything under `hosts/` is not committed.
    """
    uncommitted = uncommitted_paths(repo, [MANIFEST_FILE, HOSTS_DIR])
    if uncommitted:
        raise UncommittedChanges(
            f"Commit (or discard) these changes in '{repo}' before installing: {', '.join(uncommitted)}"
        )


@app.command()
@handle_exceptions
def install(
    ctx: typer.Context,
    repo: RepoArgument,
    host: HostOption,
    ref: RefOption = None,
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
    """
    # Reject invalid option combinations before anything else, including the confirmation prompt
    if from_role and skip_roles:
        raise MutuallyExclusiveOpts("--from and --skip-role are mutually exclusive.")

    if not is_archiso():
        raise NotArchISOEnvironment("You must run the script from an official Arch Linux live ISO.")

    # The specs hold everything the install needs, so a temporary clone is only needed while loading them
    with checkout(repo, ref) as path:
        # Validation errors come first: they are what the user has to fix before committing
        install_spec, system_spec = load_host_config(path, host)

        # A clone is one commit by construction; a local working tree must match its last commit
        if ref is None and not is_remote(repo):
            _require_committed_repo(path)

        # What the installed system follows (ADR-0008): the repo as given, and without `--ref` the point HEAD is at
        machine = MachineConfig(repo=repo, ref=ref if ref is not None else head_ref(path), host=host)

    skipped = _roles_before(from_role) if from_role else (skip_roles or [])
    will_wipe = _Role.SETUP_DISKS not in skipped and (force_wipe or not disk_setup_done())

    # Ask user for confirmation before touching anything. Only warn about data loss when the disk will be wiped.
    if not no_confirm:
        disk = install_spec.disks.disk
        if will_wipe:
            prompt = f"WARNING! All the data in '{disk}' will be erased. Are you sure you want to proceed?"
        elif _Role.SETUP_DISKS in skipped:
            prompt = f"Disk setup is skipped, '{disk}' will be used as it is. Continue?"
        else:
            prompt = (
                f"'{disk}' was already set up in this session and will be reused (use --force-wipe to start over). "
                "Continue?"
            )
        typer.confirm(prompt, abort=True)

    plan = Plan(install_spec, system_spec, machine)
    runner = run_install(plan, quiet=quiet, skip_tags=[r.value for r in skipped] or None, force_wipe=force_wipe)

    if runner.status != "successful":
        raise InstallationFailed(f"Installation {runner.status} (rc={runner.rc})")
