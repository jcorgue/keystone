"""
Suite of integration tests for an encrypted install (LVM on LUKS), unlocked at boot by typing the passphrase.
"""

from collections.abc import Iterator

import pytest

from tests.integration.conftest import VmFactory
from tests.integration.sandbox import (
    HOST,
    LIVE_REPO,
    LUKS_PASSPHRASE,
    Firmware,
    Sandbox,
    assert_system_running,
    boot_installed,
    bootstrap,
    commit,
    device_chain,
    enable_ssh,
    init_repo,
    install,
    mount_source,
    replace_in_file,
)

pytestmark = pytest.mark.integration

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture(scope="module")
def encrypted(make_vm: VmFactory) -> Iterator[Sandbox]:
    """
    Install with encryption on and the passphrase exported, then boot from disk and unlock it.
    """
    with make_vm("encryption") as vm:
        vm.start("cd", Firmware.UEFI)
        bootstrap(vm)
        result = init_repo(vm)
        assert result.returncode == 0, result.stdout + result.stderr
        enable_ssh(vm)
        # The only `enabled` key in install.yml
        replace_in_file(vm, f"{LIVE_REPO}/hosts/{HOST}/install.yml", "    enabled: false", "    enabled: true")
        commit(vm, "Enable SSH and encryption")

        result = install(vm, env={"KEYSTONE_LUKS_PASSPHRASE": LUKS_PASSPHRASE})
        assert result.returncode == 0, result.stdout + result.stderr

        boot_installed(vm, Firmware.UEFI, encrypted=True)
        yield vm


# ----------------------
# Tests
# ----------------------


def test_system_is_running(encrypted: Sandbox):
    """
    Test that the encrypted system, once unlocked with the passphrase, boots with every systemd unit started.

    On failure, the message lists the failed units.
    """
    assert_system_running(encrypted)


def test_root_is_on_luks(encrypted: Sandbox):
    """
    Test that `/` sits on a LUKS container: its device's chain down to the disk includes a `crypt` device.
    """
    assert "crypt" in device_chain(encrypted, mount_source(encrypted, "/"), "TYPE")


def test_home_is_on_luks(encrypted: Sandbox):
    """
    Test that `/home` sits on a LUKS container too: with LVM on LUKS, every logical volume is encrypted.
    """
    assert "crypt" in device_chain(encrypted, mount_source(encrypted, "/home"), "TYPE")
