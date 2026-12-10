"""
Suite of integration tests for an encrypted install (LVM on LUKS), unlocked at boot by typing the passphrase.
"""

from collections.abc import Iterator

import pytest

from tests.integration.conftest import VmFactory
from tests.integration.sandbox import HOST, LIVE_REPO, LUKS_PASSPHRASE, Firmware, KeystoneVM

pytestmark = pytest.mark.integration

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture(scope="module")
def encrypted(make_vm: VmFactory) -> Iterator[KeystoneVM]:
    """
    Install with encryption on and the passphrase exported, then boot from disk and unlock it.
    """
    with make_vm("encryption") as vm:
        vm.start("cd", Firmware.UEFI)
        vm.bootstrap()
        result = vm.init_repo()
        assert result.returncode == 0, result.stdout + result.stderr
        vm.enable_ssh()
        # The only `enabled` key in install.yml
        vm.replace_in_file(f"{LIVE_REPO}/hosts/{HOST}/install.yml", "    enabled: false", "    enabled: true")
        vm.commit("Enable SSH and encryption")

        result = vm.install(env={"KEYSTONE_LUKS_PASSPHRASE": LUKS_PASSPHRASE})
        assert result.returncode == 0, result.stdout + result.stderr

        vm.boot_installed(Firmware.UEFI, encrypted=True)
        yield vm


# ----------------------
# Tests
# ----------------------


def test_system_is_running(encrypted: KeystoneVM):
    """
    Test that the encrypted system, once unlocked with the passphrase, boots with every systemd unit started.

    On failure, the message lists the failed units.
    """
    encrypted.assert_system_running()


def test_root_is_on_luks(encrypted: KeystoneVM):
    """
    Test that `/` sits on a LUKS container: its device's chain down to the disk includes a `crypt` device.
    """
    assert "crypt" in encrypted.device_chain(encrypted.mount_source("/"), "TYPE")


def test_home_is_on_luks(encrypted: KeystoneVM):
    """
    Test that `/home` sits on a LUKS container too: with LVM on LUKS, every logical volume is encrypted.
    """
    assert "crypt" in encrypted.device_chain(encrypted.mount_source("/home"), "TYPE")
