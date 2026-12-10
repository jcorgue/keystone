"""
Suite of integration tests for an encrypted install (LVM on LUKS), unlocked at boot by typing the passphrase.
"""

from collections.abc import Iterator

import pytest

from tests.integration.conftest import Scenario, VmFactory
from tests.integration.sandbox import LIVE_REPO, Firmware, KeystoneSandbox

pytestmark = pytest.mark.integration

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture(scope="module")
def encrypted(make_vm: VmFactory, scenario: Scenario) -> Iterator[KeystoneSandbox]:
    """
    Install with encryption on and the passphrase exported, then boot from disk and unlock it.
    """
    with make_vm("encryption") as vm:
        vm.start("cd", Firmware.UEFI)
        vm.bootstrap()
        result = vm.init_repo(
            host=scenario.host,
            hostname=scenario.hostname,
            user=scenario.user,
            password=scenario.password,
            timezone=scenario.timezone,
            keymap=scenario.keymap,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        vm.enable_ssh(scenario.host)
        # The only `enabled` key in install.yml
        vm.replace_in_file(f"{LIVE_REPO}/hosts/{scenario.host}/install.yml", "    enabled: false", "    enabled: true")
        vm.commit("Enable SSH and encryption")

        result = vm.install(scenario.host, env={"KEYSTONE_LUKS_PASSPHRASE": scenario.luks_passphrase})
        assert result.returncode == 0, result.stdout + result.stderr

        vm.boot_installed(
            Firmware.UEFI, user=scenario.user, password=scenario.password, luks_passphrase=scenario.luks_passphrase
        )
        yield vm


# ----------------------
# Tests
# ----------------------


def test_system_is_running(encrypted: KeystoneSandbox):
    """
    Test that the encrypted system, once unlocked with the passphrase, boots with every systemd unit started.

    On failure, the message lists the failed units.
    """
    encrypted.assert_system_running()


def test_root_is_on_luks(encrypted: KeystoneSandbox):
    """
    Test that `/` sits on a LUKS container: its device's chain down to the disk includes a `crypt` device.
    """
    assert "crypt" in encrypted.device_chain(encrypted.mount_source("/"), "TYPE")


def test_home_is_on_luks(encrypted: KeystoneSandbox):
    """
    Test that `/home` sits on a LUKS container too: with LVM on LUKS, every logical volume is encrypted.
    """
    assert "crypt" in encrypted.device_chain(encrypted.mount_source("/home"), "TYPE")
