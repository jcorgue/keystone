"""
Fixtures used in multiple test modules.
"""

import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from keystone.contract import InstallSpec, SystemSpec
from tests.fixtures import (
    DISK,
    DISK_BY_ID,
    DISK_USABLE_BYTES,
    LUKS_ENV_VAR,
    LUKS_PASSPHRASE,
    VALID_HOST,
    VALID_REPO,
    WIFI_ENV_VAR,
    WIFI_IFACE,
    WIFI_PASSPHRASE,
    ConfigOrigin,
    full_install_data,
    full_system_data,
    minimal_install_data,
    minimal_system_data,
)

# Captured before any test patches it: `no_subprocess` replaces `subprocess.run` on the module itself
_REAL_SUBPROCESS_RUN = subprocess.run

# Disable rich formatting to prevent ANSI escape codes from breaking string assertions
os.environ["NO_COLOR"] = "1"
os.environ["TERM"] = "dumb"
# Wide enough that rich never wraps a message inside a panel
os.environ["COLUMNS"] = "250"
# Typer forces a terminal under GITHUB_ACTIONS; with TERM=dumb rich then fixes the width at 80 and ignores COLUMNS
os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"

# ----------------------
# Live-system fixtures
# ----------------------


@pytest.fixture(autouse=True)
def no_subprocess(monkeypatch):
    """
    Fail any test that reaches a real `subprocess.run` through `probe`.

    Unit tests never touch the running system. Probe tests that exercise the subprocess paths replace this mock
    with their own.
    """

    def _fail(*args, **kwargs):
        raise AssertionError(f"Unexpected real subprocess call in a unit test: {args!r}")

    monkeypatch.setattr("keystone.probe.subprocess.run", _fail)


# ----------------------
# Git fixtures
# ----------------------


@pytest.fixture
def real_git(monkeypatch) -> Callable[..., str]:
    """
    Allow real git, isolated from the developer's config, and return a helper that runs it in a directory.

    `no_subprocess` patches `subprocess.run` on the module itself, so this reopens it for the whole test: only use
    it in tests that mock the live-system probes. Git runs on files under `tmp_path`, never on system state.
    """
    monkeypatch.setattr(subprocess, "run", _REAL_SUBPROCESS_RUN)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "keystone tests")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "tests@keystone.invalid")

    def _git(cwd: Path, *args: str) -> str:
        result = _REAL_SUBPROCESS_RUN(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)
        return result.stdout.strip()

    return _git


@pytest.fixture
def config_origin(real_git, tmp_path) -> ConfigOrigin:
    """
    A copy of the valid test repo under git, whose `marker` file names the ref it was read from.

    History: the first commit is valid and tagged `v1`; branch `dev` adds a commit on top of it; `main`, the default
    branch, then breaks the host's config, so only `v1` and `dev` validate.
    """
    path = tmp_path / "origin"
    shutil.copytree(VALID_REPO, path)
    real_git(path, "init", "--quiet", "--initial-branch=main")

    def _commit(marker: str) -> None:
        (path / "marker").write_text(marker)
        real_git(path, "add", "--all")
        real_git(path, "commit", "--quiet", "--message", marker)

    _commit("v1")
    real_git(path, "tag", "v1")
    v1 = real_git(path, "rev-parse", "HEAD")

    real_git(path, "switch", "--quiet", "--create", "dev")
    _commit("dev")

    real_git(path, "switch", "--quiet", "main")
    (path / "hosts" / VALID_HOST / "config.yml").write_text("storage: [unclosed\n")
    _commit("main")
    return ConfigOrigin(path, v1)


@dataclass
class LiveSystem:
    """
    Mocked live-system state, as seen by `contract` and `plan`.

    Defaults describe a healthy UEFI machine where every check passes. Tests tweak the mocks (`return_value`,
    `side_effect`) or the `env` dict to describe the machine they need.
    """

    env: dict[str, str] = field(default_factory=dict)
    disk_kernel_path: MagicMock = field(default_factory=lambda: MagicMock(side_effect=lambda device: device))
    """Every disk is given by its kernel path; a test of a `/dev/disk/by-id` link maps it with `side_effect`."""
    disk_stable_path: MagicMock = field(default_factory=lambda: MagicMock(return_value=None))
    """No disk has a stable link unless a test gives one, so the fixtures' disks raise no unstable-name warning."""
    disk_exists: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    disk_usable_space: MagicMock = field(default_factory=lambda: MagicMock(return_value=DISK_USABLE_BYTES))
    locale_exists: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    timezone_exists: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    keymap_exists: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    wifi_interface: MagicMock = field(default_factory=lambda: MagicMock(return_value=WIFI_IFACE))
    detect_gpus: MagicMock = field(default_factory=lambda: MagicMock(return_value=[("qemu", "")]))
    packages_not_found: MagicMock = field(default_factory=lambda: MagicMock(return_value=[]))
    list_volume_groups: MagicMock = field(default_factory=lambda: MagicMock(return_value={}))
    list_crypt_devices: MagicMock = field(default_factory=lambda: MagicMock(return_value=[]))
    is_boot_efi: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))

    def env_var(self, name: str) -> str | None:
        """Stand-in for `probe.env_var`: reads `env`, treating empty values as unset."""
        return self.env.get(name) or None


_PROBES_BY_MODULE = {
    "keystone.contract": (
        "disk_kernel_path",
        "disk_stable_path",
        "disk_exists",
        "disk_usable_space",
        "locale_exists",
        "timezone_exists",
        "keymap_exists",
        "wifi_interface",
        "detect_gpus",
        "packages_not_found",
        "list_volume_groups",
        "env_var",
    ),
    "keystone.plan": (
        "disk_kernel_path",
        "disk_usable_space",
        "wifi_interface",
        "detect_gpus",
        "is_boot_efi",
        "list_volume_groups",
        "list_crypt_devices",
        "env_var",
    ),
}
"""Probe functions each module imports, patched where they are imported (not in `probe` itself)."""


@pytest.fixture
def live_system(monkeypatch) -> LiveSystem:
    """
    Patch every probe `contract` and `plan` use with the mocks of a `LiveSystem`.

    Both modules share the same mock objects, so tweaking one affects validation and planning alike.
    """
    system = LiveSystem()

    for module, names in _PROBES_BY_MODULE.items():
        for name in names:
            monkeypatch.setattr(f"{module}.{name}", getattr(system, name))

    return system


@pytest.fixture
def disk_by_id(live_system, install_data) -> dict:
    """
    Install data whose `storage.disk` is a `/dev/disk/by-id` link to `DISK`, which the live system resolves.
    """
    install_data["storage"]["disk"] = DISK_BY_ID
    live_system.disk_kernel_path.side_effect = lambda device: DISK if device == DISK_BY_ID else device
    return install_data


@pytest.fixture
def secrets_env(live_system) -> LiveSystem:
    """
    Live system with the default LUKS and Wi-Fi passphrase variables set.
    """
    live_system.env.update({LUKS_ENV_VAR: LUKS_PASSPHRASE, WIFI_ENV_VAR: WIFI_PASSPHRASE})
    return live_system


# ----------------------
# Config fixtures
# ----------------------


@pytest.fixture
def install_data() -> dict[str, Any]:
    """
    Raw data of the smallest valid `InstallSpec`.
    """
    return minimal_install_data()


@pytest.fixture
def system_data() -> dict[str, Any]:
    """
    Raw data of the smallest valid `SystemSpec`.
    """
    return minimal_system_data()


@pytest.fixture
def full_install() -> dict[str, Any]:
    """
    Raw data of an `InstallSpec` that enables every optional feature.
    """
    return full_install_data()


@pytest.fixture
def full_system() -> dict[str, Any]:
    """
    Raw data of a `SystemSpec` that enables every optional feature.
    """
    return full_system_data()


@pytest.fixture
def make_install(live_system) -> Callable[..., InstallSpec]:
    """
    Factory that validates raw `InstallSpec` data against the mocked live system.

    Full validation by default; pass `schema_only=True` to skip the live-system checks, or `warn_unchecked=True` to
    skip those a probe can't run with a warning, as `validate` does.
    """

    def _make(data: dict[str, Any], schema_only: bool = False, warn_unchecked: bool = False) -> InstallSpec:
        return InstallSpec.model_validate(data, context={"schema_only": schema_only, "warn_unchecked": warn_unchecked})

    return _make


@pytest.fixture
def make_system(live_system) -> Callable[..., SystemSpec]:
    """
    Factory that validates raw `SystemSpec` data against the mocked live system.

    Full validation by default; pass `schema_only=True` to skip the live-system checks, or `warn_unchecked=True` to
    skip those a probe can't run with a warning, as `validate` does.
    """

    def _make(data: dict[str, Any], schema_only: bool = False, warn_unchecked: bool = False) -> SystemSpec:
        return SystemSpec.model_validate(data, context={"schema_only": schema_only, "warn_unchecked": warn_unchecked})

    return _make
