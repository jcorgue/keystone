"""
Fixtures used in multiple test modules.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

from keystone.contract import InstallSpec, SystemSpec
from tests.fixtures import (
    DISK_USABLE_BYTES,
    LUKS_ENV_VAR,
    LUKS_PASSPHRASE,
    WIFI_ENV_VAR,
    WIFI_IFACE,
    WIFI_PASSPHRASE,
    full_install_data,
    full_system_data,
    minimal_install_data,
    minimal_system_data,
)

# Disable rich formatting to prevent ANSI escape codes from breaking string assertions
os.environ["NO_COLOR"] = "1"
os.environ["TERM"] = "dumb"
# Wide enough that rich never wraps a message inside a panel
os.environ["COLUMNS"] = "250"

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


@dataclass
class LiveSystem:
    """
    Mocked live-system state, as seen by `contract` and `plan`.

    Defaults describe a healthy UEFI machine where every check passes. Tests tweak the mocks (`return_value`,
    `side_effect`) or the `env` dict to describe the machine they need.
    """

    env: dict[str, str] = field(default_factory=dict)
    disk_exists: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    disk_usable_space: MagicMock = field(default_factory=lambda: MagicMock(return_value=DISK_USABLE_BYTES))
    locale_exists: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    timezone_exists: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    keymap_exists: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    wifi_interface: MagicMock = field(default_factory=lambda: MagicMock(return_value=WIFI_IFACE))
    detect_gpus: MagicMock = field(default_factory=lambda: MagicMock(return_value=[("qemu", "")]))
    pacman_sync_dbs_present: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))
    packages_not_found: MagicMock = field(default_factory=lambda: MagicMock(return_value=[]))
    is_boot_efi: MagicMock = field(default_factory=lambda: MagicMock(return_value=True))

    def env_var(self, name: str) -> str | None:
        """Stand-in for `probe.env_var`: reads `env`, treating empty values as unset."""
        return self.env.get(name) or None


_PROBES_BY_MODULE = {
    "keystone.contract": (
        "disk_exists",
        "disk_usable_space",
        "locale_exists",
        "timezone_exists",
        "keymap_exists",
        "wifi_interface",
        "detect_gpus",
        "pacman_sync_dbs_present",
        "packages_not_found",
        "env_var",
    ),
    "keystone.plan": ("disk_usable_space", "wifi_interface", "detect_gpus", "is_boot_efi", "env_var"),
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
    Raw data of the smallest valid `install.yml`.
    """
    return minimal_install_data()


@pytest.fixture
def system_data() -> dict[str, Any]:
    """
    Raw data of the smallest valid `system.yml`.
    """
    return minimal_system_data()


@pytest.fixture
def full_install() -> dict[str, Any]:
    """
    Raw data of an `install.yml` that enables every optional feature.
    """
    return full_install_data()


@pytest.fixture
def full_system() -> dict[str, Any]:
    """
    Raw data of a `system.yml` that enables every optional feature.
    """
    return full_system_data()


@pytest.fixture
def make_install(live_system) -> Callable[..., InstallSpec]:
    """
    Factory that validates raw `install.yml` data against the mocked live system.

    Full validation by default; pass `schema_only=True` to skip the live-system checks.
    """

    def _make(data: dict[str, Any], schema_only: bool = False) -> InstallSpec:
        return InstallSpec.model_validate(data, context={"schema_only": schema_only})

    return _make


@pytest.fixture
def make_system(live_system) -> Callable[..., SystemSpec]:
    """
    Factory that validates raw `system.yml` data against the mocked live system.

    Full validation by default; pass `schema_only=True` to skip the live-system checks.
    """

    def _make(data: dict[str, Any], schema_only: bool = False) -> SystemSpec:
        return SystemSpec.model_validate(data, context={"schema_only": schema_only})

    return _make
