"""
Thin wrapper around ansible-runner, wiring it to the Ansible content bundled inside
this package `keystone.ansible`.

This is the only module that interacts directly with Ansible.
"""

# TODO: Confirm LUKS_PASSPHRASE / WIFI_PSK env vars actually reach the ansible-playbook

from collections.abc import Callable
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any

import ansible_runner

from .plan import Plan

_MAX_ARTIFACTS = 3
_PLAYBOOK = "site.yml"
_INVENTORY = "inventory.yml"
_PRIVATE_DATA_DIR = Path("/tmp/keystone-private-data-dir")


def run_install(
    plan: Plan,
    *,
    quiet: bool = True,
    skip_tags: list[str] | None = None,
    force_wipe: bool = False,
    event_handler: Callable[[dict[str, Any]], bool] | None = None,
) -> ansible_runner.runner.Runner:
    """
    Run the bundled `site.yml` against a validated config.

    Resolves the playbook and roles shipped inside keystone/ansible/
    and hands them to ansible-runner along with the config as extravars.

    Args:
        plan: The formatted execution plan.
        event_handler: Optional callback invoked for every Ansible event.
        quiet: Omit Ansible's output.
        skip_tags: Tags to be omitted.
        force_wipe: Force disk wipe even if a previous setup is detected.

    Returns:
        ansible_runner.runner.Runner: The `Runner` object.

    Raises:
        TypeError: If ansible-runner returns something other than a `Runner`.
    """
    # ansible-runner refuses a missing private_data_dir; it only creates the subdirectories itself
    _PRIVATE_DATA_DIR.mkdir(mode=0o700, exist_ok=True)

    extravars = {"keystone": plan.ansible_vars, "keystone_force_wipe": force_wipe}

    with as_file(files("keystone.ansible")) as ansible_root:
        result = ansible_runner.run(
            private_data_dir=_PRIVATE_DATA_DIR,
            project_dir=str(ansible_root),
            playbook=_PLAYBOOK,
            roles_path=str(ansible_root / "roles"),
            inventory=str(ansible_root / _INVENTORY),
            extravars=extravars,
            rotate_artifacts=_MAX_ARTIFACTS,
            event_handler=event_handler,
            quiet=quiet,
            skip_tags=skip_tags,
        )

    # `run()` only returns a Transmitter/Worker/Processor when `streamer=` is passed, which keystone never does.
    if not isinstance(result, ansible_runner.runner.Runner):
        raise TypeError(f"ansible_runner.run() returned {type(result).__name__}, expected Runner")
    return result
