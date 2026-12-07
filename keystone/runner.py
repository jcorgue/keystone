"""
Thin wrapper around ansible-runner, wiring it to the Ansible content bundled inside
this package `keystone.ansible`.

This is the only module that interacts directly with Ansible.
"""

import json
import tempfile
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

    ansible-runner records the command line (extravars included) and the child's full environment in
    `artifacts/<id>/command`, so secrets travel in a temporary 0600 file, read in Ansible as `keystone_secrets`,
    and the environment variables they came from are blanked for the child.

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

    with (
        as_file(files("keystone.ansible")) as ansible_root,
        tempfile.NamedTemporaryFile("w", prefix="keystone-secrets-", suffix=".json", delete_on_close=False) as secrets,
    ):
        json.dump(plan.secrets, secrets)
        secrets.close()

        extravars = {
            "keystone": plan.ansible_vars,
            "keystone_force_wipe": force_wipe,
            "keystone_secrets_path": secrets.name,
        }
        result = ansible_runner.run(
            private_data_dir=_PRIVATE_DATA_DIR,
            project_dir=str(ansible_root),
            playbook=_PLAYBOOK,
            roles_path=str(ansible_root / "roles"),
            inventory=str(ansible_root / _INVENTORY),
            extravars=extravars,
            envvars=dict.fromkeys(plan.secret_env_vars, ""),
            # Otherwise extravars/envvars are written once to `env/` and that stale file is reused on every run
            suppress_env_files=True,
            rotate_artifacts=_MAX_ARTIFACTS,
            event_handler=event_handler,
            quiet=quiet,
            skip_tags=skip_tags,
        )

    # `run()` only returns a Transmitter/Worker/Processor when `streamer=` is passed, which keystone never does.
    if not isinstance(result, ansible_runner.runner.Runner):
        raise TypeError(f"ansible_runner.run() returned {type(result).__name__}, expected Runner")
    return result
