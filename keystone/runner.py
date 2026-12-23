"""
Thin wrapper around ansible-runner, wiring it to the Ansible content bundled inside
this package `keystone.ansible`.

This is the only module that interacts directly with Ansible.
"""

import json
import shlex
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any, cast

import ansible_runner
import yaml

from .__version__ import __issues_url__
from .plan import Plan

_MAX_ARTIFACTS = 3
_PLAYBOOK = "site.yml"
_PRIVATE_DATA_DIR = Path("/tmp/keystone-private-data-dir")

# ansible-runner runs `ansible-playbook` from PATH by default, and the package's virtualenv is not on PATH (ADR-0010):
# run the one installed next to keystone instead, whatever else PATH holds.
_ANSIBLE_PLAYBOOK = str(Path(sys.prefix) / "bin" / "ansible-playbook")

_FAILURE_EVENTS = frozenset({"runner_on_failed", "runner_on_unreachable"})
"""ansible-runner events of a task that failed. One stops the run unless its `ignore_errors` is set."""

# The package installs the pinned collections (`requirements.yml`) next to its virtualenv, on the target and where
# bootstrap.sh extracts it on the ISO. Ansible searches only there, so collections installed elsewhere (root's
# ~/.ansible, the system) can't change what keystone runs.
# https://github.com/jcorgue/keystone/issues/116
_COLLECTIONS_PATH = Path(sys.prefix) / "ansible-collections"
_COLLECTIONS_ENV = {
    "ANSIBLE_COLLECTIONS_PATH": str(_COLLECTIONS_PATH),
    # Otherwise Ansible also searches `ansible_collections` in the interpreter's sys.path (site-packages)
    "ANSIBLE_COLLECTIONS_SCAN_SYS_PATH": "False",
}


class _Lifecycle(StrEnum):
    """
    The command that runs the playbook: `keystone install` or `keystone apply`.
    """

    INSTALL = "install"
    APPLY = "apply"


class _UnsafeDumper(yaml.SafeDumper):
    """
    YAML dumper that writes every string tagged `!unsafe`, keys included, for the variables keystone passes to
    Ansible. Numbers, booleans and null keep their type.

    Ansible templates the strings of the variables a task reads: Jinja in a config value (an SSID with `{{ … }}`) would
    run during the install, as root. Extra vars count as a trusted source in ansible-core 2.18 and 2.19 alike, so only
    an unsafe value stays data. JSON can't carry the tag, so the variables travel in a YAML file (`-e @file`).
    https://github.com/jcorgue/keystone/issues/136
    """


def _represent_unsafe(dumper: yaml.SafeDumper, value: str) -> yaml.ScalarNode:
    """
    Represent a string as an `!unsafe` scalar.
    """
    return dumper.represent_scalar("!unsafe", str(value))


_UnsafeDumper.add_representer(str, _represent_unsafe)  # Plain `str`: `SafeDumper` has its own for it
_UnsafeDumper.add_multi_representer(str, _represent_unsafe)  # Its subclasses: the `StrEnum`s (`Shell`…)


@dataclass(frozen=True)
class PlaybookResult:
    """
    How a playbook run ended, so callers never handle ansible-runner's own objects.
    """

    status: str
    """ansible-runner's final status: 'successful', 'failed', 'timeout' or 'canceled'."""

    rc: int | None
    """The playbook's exit code; None if it never ran."""
    failed_role: str | None = None
    """The role of the task that stopped the run; None if nothing failed or that task is outside a role."""

    failed_task: str | None = None
    """The name of the task that stopped the run; None if nothing failed."""

    @property
    def succeeded(self) -> bool:
        """Whether the run succeeded."""
        return self.status == "successful"


def _inventory(plan: Plan, lifecycle: _Lifecycle) -> dict[str, Any]:
    """
    Build the inventory for a lifecycle: where each play of `site.yml` runs.

    `target` is the system being configured: reached through `arch-chroot` while installing, the machine itself
    afterwards. The roles never know which; only the connection changes. `iso` is the live ISO, which only `install`
    has.

    Args:
        plan: The execution plan, whose values fill the variables every play shares.
        lifecycle: The command that runs the playbook.

    Returns:
        dict[str, Any]: The inventory, in the YAML/JSON inventory structure ansible-runner accepts as a dict.
    """
    is_install = lifecycle == _Lifecycle.INSTALL

    # Shared by every host. ansible-runner writes the inventory into the private data dir, so it must hold no secret.
    # Only keystone's own values: the config reaches the roles through `keystone` alone, passed unsafe (`_UnsafeDumper`)
    common_vars = {
        "system_root": plan.ansible_vars["system_root"],
        "ansible_python_interpreter": "/usr/bin/python",
        # Secrets stay out of extravars and of this inventory: keystone writes them to a temporary 0600 file, which
        # this template reads when a task uses them. Consuming tasks set no_log. A lookup's result is unsafe: Ansible
        # never templates a secret, whatever it holds
        "keystone_secrets": "{{ lookup('file', keystone_secrets_path) | from_json }}",
    }
    chroot = {
        "ansible_host": plan.ansible_vars["system_root"],
        "ansible_chroot_exe": "arch-chroot",
        "ansible_chroot_disable_root_check": True,
        "ansible_connection": "community.general.chroot",
    }
    local = {"ansible_host": "localhost", "ansible_connection": "local"}

    hosts = {"target": chroot if is_install else local}

    # Without an `iso` host, the ISO-only plays match nothing and are skipped
    if is_install:
        hosts["iso"] = local

    return {"all": {"hosts": hosts, "vars": common_vars}}


def _run_playbook(
    plan: Plan,
    *,
    lifecycle: _Lifecycle,
    lifecycle_extravars: dict[str, Any],
    quiet: bool,
    skip_tags: list[str] | None,
    event_handler: Callable[[dict[str, Any]], bool] | None,
) -> PlaybookResult:
    """
    Run the bundled `site.yml` against a validated config, for one lifecycle.

    Resolves the playbook and roles shipped inside keystone/ansible/ and hands them to ansible-runner, with the
    inventory of the lifecycle and the config as an extra vars file, every string in it unsafe (`_UnsafeDumper`).

    ansible-runner records the command line (extravars included) and the child's full environment in
    `artifacts/<id>/command`, so secrets travel in a temporary 0600 file, read in Ansible as `keystone_secrets`,
    and the environment variables they came from are blanked for the child.

    It runs the `ansible-playbook` of keystone's own virtualenv, and Ansible looks for collections only in
    `_COLLECTIONS_PATH`.

    Args:
        plan: The formatted execution plan.
        lifecycle: The command running the playbook: picks the inventory and reaches Ansible as `keystone_lifecycle`.
        lifecycle_extravars: Extravars only this lifecycle passes, added to the ones every run has.
        quiet: Omit Ansible's output.
        skip_tags: Tags to be omitted.
        event_handler: Callback invoked for every Ansible event, if any.

    Returns:
        PlaybookResult: How the run ended, and where it stopped if it failed.

    Raises:
        TypeError: If ansible-runner returns something other than a `Runner`.
    """
    _PRIVATE_DATA_DIR.mkdir(mode=0o700, exist_ok=True)
    failure: dict[str, Any] = {}

    with (
        as_file(files("keystone.ansible")) as ansible_root,
        tempfile.NamedTemporaryFile("w", prefix="keystone-secrets-", suffix=".json", delete_on_close=False) as secrets,
        tempfile.NamedTemporaryFile("w", prefix="keystone-vars-", suffix=".yml", delete_on_close=False) as ansible_vars,
    ):
        json.dump(plan.secrets, secrets)
        secrets.close()
        yaml.dump({"keystone": plan.ansible_vars}, ansible_vars, Dumper=_UnsafeDumper, allow_unicode=True)
        ansible_vars.close()

        extravars = {
            "keystone_lifecycle": lifecycle,
            "keystone_issues_url": __issues_url__,
            "keystone_secrets_path": secrets.name,
            **lifecycle_extravars,
        }

        def _record_failure(event: dict[str, Any]) -> bool:
            """
            Record the first failure that isn't ignored, where the run stopped, then pass the event on to the caller's
            handler.

            Returns:
                bool: What the caller's `event_handler` returned for the event, or True if the caller passed none.
                    ansible-runner writes the event to the artifacts only when it is True.
            """
            nonlocal failure
            data = event.get("event_data", {})

            if not failure and event.get("event") in _FAILURE_EVENTS and not data.get("ignore_errors"):
                failure = data

            return event_handler(event) if event_handler else True

        result = ansible_runner.run(
            binary=_ANSIBLE_PLAYBOOK,
            # With `binary`, ansible-runner builds a raw command that leaves out `playbook=`: pass it as an argument,
            # then the config, in the file `_UnsafeDumper` wrote
            cmdline=f"{_PLAYBOOK} -e @{shlex.quote(ansible_vars.name)}",
            private_data_dir=_PRIVATE_DATA_DIR,
            project_dir=str(ansible_root),
            roles_path=str(ansible_root / "roles"),
            inventory=_inventory(plan, lifecycle),
            extravars=extravars,
            envvars={**_COLLECTIONS_ENV, **dict.fromkeys(plan.secret_env_vars, "")},
            # Otherwise extravars/envvars are written once to `env/` and that stale file is reused on every run
            suppress_env_files=True,
            rotate_artifacts=_MAX_ARTIFACTS,
            event_handler=_record_failure,
            quiet=quiet,
            # ansible-runner adds it to the command line as it is: `--skip-tags` takes a comma-separated list
            skip_tags=",".join(skip_tags) if skip_tags else None,
        )

    # `run()` only returns a Transmitter/Worker/Processor when `streamer=` is passed, which keystone never does.
    if not isinstance(result, ansible_runner.runner.Runner):
        raise TypeError(f"ansible_runner.run() returned {type(result).__name__}, expected Runner")

    # ansible-runner is untyped. Its source sets `Runner.status` to a str and `rc` to the playbook's exit code, None
    # until it runs. An event's data holds `task` as a str, and `role` only for a task inside a role
    return PlaybookResult(
        status=cast(str, result.status),
        rc=cast(int | None, result.rc),
        failed_role=cast(str | None, failure.get("role")),
        failed_task=cast(str | None, failure.get("task")),
    )


def run_install(
    plan: Plan,
    *,
    quiet: bool = True,
    skip_tags: list[str] | None = None,
    wipe_disk: bool,
    event_handler: Callable[[dict[str, Any]], bool] | None = None,
) -> PlaybookResult:
    """
    Run the bundled `site.yml` to install the system from the live ISO.

    Args:
        plan: The formatted execution plan.
        quiet: Omit Ansible's output.
        skip_tags: Tags to be omitted.
        wipe_disk: Whether the `setup_disks` role wipes the disk and sets it up from scratch, or keeps the setup an
            earlier run in this ISO session left. The CLI decides it; the role doesn't check for itself.
        event_handler: Optional callback invoked for every Ansible event.

    Returns:
        PlaybookResult: How the run ended, and where it stopped if it failed.

    Raises:
        TypeError: If ansible-runner returns something other than a `Runner`.
    """
    return _run_playbook(
        plan,
        lifecycle=_Lifecycle.INSTALL,
        lifecycle_extravars={"keystone_wipe_disk": wipe_disk},
        quiet=quiet,
        skip_tags=skip_tags,
        event_handler=event_handler,
    )
