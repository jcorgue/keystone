"""
Suite of integration tests for the default install with encryption on, in UEFI: the LVM layout `keystone init`
generates, on a LUKS container (LVM on LUKS), so `/`, `/home` and swap are all encrypted, unlocked at boot by typing
the passphrase. Hibernation resumes from that encrypted swap.
"""

from collections.abc import Iterator

import pytest

from tests.fixtures.sandbox import Firmware, KeystoneSandbox, Scenario, VmFactory

pytestmark = pytest.mark.integration

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture(scope="module")
def scenario() -> Scenario:
    """
    The default configuration, encrypted.
    """
    return Scenario(encrypted=True)


@pytest.fixture(scope="module")
def encrypted(make_vm: VmFactory, scenario: Scenario) -> Iterator[KeystoneSandbox]:
    """
    Install with encryption on and the passphrase exported, then boot from disk and unlock it.
    """
    with make_vm("encryption") as vm:
        vm.prepare(scenario, Firmware.UEFI)
        vm.commit("Enable SSH and encryption")

        result = vm.install(scenario)
        assert result.returncode == 0, result.stdout + result.stderr

        vm.boot_from_disk(Firmware.UEFI, scenario)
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


def test_swap_is_on_luks(encrypted: KeystoneSandbox):
    """
    Test that the active swap is a logical volume inside the LUKS container too, so memory paged out to it is never
    written to the disk in plaintext.
    """
    devices = encrypted.run("swapon --show=NAME --noheadings").stdout.split()

    assert [encrypted.device_chain(device, "TYPE") for device in devices] == [["lvm", "crypt", "part", "disk"]]


# Last in the module, since it restarts the VM the other tests share: pytest runs a module's tests in file order
def test_resumes_from_hibernation(encrypted: KeystoneSandbox, scenario: Scenario):
    """
    Test that a hibernated system, once unlocked with the passphrase, resumes from the image in its swap LV, inside
    the LUKS container, instead of booting afresh.

    The kernel draws a random `boot_id` on every boot, and a resumed system keeps the one it had. The VM did power off
    in between: `boot_from_disk` fails if QEMU doesn't exit, as when the system refuses to hibernate.
    """
    previous_boot_id = encrypted.run("cat /proc/sys/kernel/random/boot_id").stdout.strip()
    encrypted.boot_from_disk(Firmware.UEFI, scenario, hibernate=True)
    current_boot_id = encrypted.run("cat /proc/sys/kernel/random/boot_id").stdout.strip()

    assert previous_boot_id == current_boot_id
