"""
Suite of integration tests for the standard layout (one partition per mount point, no LVM), encrypted, with a
separate `/var`, booted twice.

The root partition is unlocked at boot by typing the passphrase; `/var` and `/home` are unlocked from a keyfile on
the root filesystem, through `/etc/crypttab`.
"""

from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from tests.integration.conftest import Scenario, VmFactory
from tests.integration.sandbox import GIB, LIVE_REPO, Firmware, KeystoneSandbox, changed_tasks

pytestmark = pytest.mark.integration

_KEYFILE = "/etc/cryptsetup-keys.d/non-root.key"

_ENCRYPTED_MOUNTS = {"/": "crypt_root", "/var": "crypt_var", "/home": "crypt_home"}
"""Mount point of each encrypted partition, and the name of its LUKS mapping."""

# ----------------------
# Fixtures
# ----------------------


@dataclass
class StandardInstall:
    """
    The installed system, booted from its disk and unlocked, and the output of the second install.
    """

    vm: KeystoneSandbox
    second_run: str


@pytest.fixture(scope="module")
def standard(make_vm: VmFactory, scenario: Scenario) -> Iterator[StandardInstall]:
    """
    Install the standard layout with encryption and a 4 GiB `/var` twice in the same ISO session, then boot from
    disk and unlock it.
    """
    install_file = f"{LIVE_REPO}/hosts/{scenario.host}/install.yml"
    with make_vm("standard") as vm:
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
        vm.replace_in_file(install_file, "layout: lvm", "layout: standard")
        vm.replace_in_file(install_file, "var: null", "var: 4 GiB")
        # The only `enabled` key in install.yml
        vm.replace_in_file(install_file, "    enabled: false", "    enabled: true")
        vm.commit("Use the standard layout, encrypted, with /var")

        env = {"KEYSTONE_LUKS_PASSPHRASE": scenario.luks_passphrase}
        result = vm.install(scenario.host, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        result = vm.install(scenario.host, env=env)
        assert result.returncode == 0, result.stdout + result.stderr

        vm.boot_installed(
            Firmware.UEFI, user=scenario.user, password=scenario.password, luks_passphrase=scenario.luks_passphrase
        )
        yield StandardInstall(vm, result.stdout)


# ----------------------
# Install
# ----------------------


def test_second_install_changes_nothing(standard: StandardInstall):
    """
    Test that running `keystone install` again reports no changes with this layout either, including the tasks only
    it runs: adding the keyfile to the `/var` and `/home` containers and writing `/etc/crypttab`.
    """
    changed = changed_tasks(standard.second_run)

    assert all(count == 0 for count in changed.values()), changed


# ----------------------
# Boot
# ----------------------


def test_system_is_running(standard: StandardInstall):
    """
    Test that the system, once its root is unlocked with the passphrase, boots with every systemd unit started:
    `/var` and `/home` were unlocked from the keyfile without asking for anything.

    On failure, the message lists the failed units.
    """
    standard.vm.assert_system_running()


# ----------------------
# Disks
# ----------------------


@pytest.mark.parametrize(("mount", "mapping"), _ENCRYPTED_MOUNTS.items())
def test_partition_is_on_luks(standard: StandardInstall, mount: str, mapping: str):
    """
    Test that each mount point has its own partition, encrypted on its own: it is mounted from its LUKS mapping,
    which sits directly on a partition of the disk, with no LVM in between.
    """
    vm = standard.vm

    assert vm.mount_source(mount) == f"/dev/mapper/{mapping}"
    assert vm.device_chain(vm.mount_source(mount), "TYPE") == ["crypt", "part", "disk"]


@pytest.mark.parametrize(("mount", "size_gib"), [("/", 40), ("/var", 4)])
def test_partition_size(standard: StandardInstall, mount: str, size_gib: int):
    """
    Test that the fixed-size partitions are exactly as large as configured.

    Compares the partition under the LUKS mapping: the mapping is smaller by the LUKS header.
    """
    vm = standard.vm
    partition_size = int(vm.device_chain(vm.mount_source(mount), "SIZE")[1])

    assert partition_size == size_gib * GIB


def test_crypttab_unlocks_with_the_keyfile(standard: StandardInstall):
    """
    Test that `/etc/crypttab` unlocks `/var` and `/home`, and only them, with the keyfile; root is unlocked by the
    initramfs, not by crypttab.
    """
    vm = standard.vm
    entries = {}
    for line in vm.run("cat /etc/crypttab", sudo=True).stdout.splitlines():
        fields = line.split()
        if fields and not fields[0].startswith("#"):
            entries[fields[0]] = fields[2]

    assert entries == {"crypt_var": _KEYFILE, "crypt_home": _KEYFILE}


def test_keyfile_is_readable_by_root_only(standard: StandardInstall):
    """
    Test that the keyfile, which unlocks `/var` and `/home` without a passphrase, is owned by root and readable by
    no one else.
    """
    assert standard.vm.run(f"stat --format='%U %a' {_KEYFILE}", sudo=True).stdout.strip() == "root 400"


def test_swap_is_active(standard: StandardInstall):
    """
    Test that exactly one swap device is in use at boot, and that it is the template's 8 GiB partition.

    Compares the partition size, not the swap space: the swap header takes a page.
    """
    devices = standard.vm.run("swapon --show=NAME --noheadings").stdout.split()

    assert [standard.vm.device_size(device) for device in devices] == [8 * GIB]


# ----------------------
# Second boot
# ----------------------


# Last in the module, since it reboots the VM the other tests share: pytest runs a module's tests in file order
def test_second_boot(standard: StandardInstall, scenario: Scenario):
    """
    Test that the system boots a second time just as it did the first: unlocked with the passphrase, every unit
    started, and every encrypted partition mounted from its mapping again.

    The first boot runs one-time setup (e.g. `machine-id`) that could hide a problem left for later boots.
    """
    vm = standard.vm

    vm.boot_installed(
        Firmware.UEFI, user=scenario.user, password=scenario.password, luks_passphrase=scenario.luks_passphrase
    )

    vm.assert_system_running()
    assert {mount: vm.mount_source(mount) for mount in _ENCRYPTED_MOUNTS} == {
        mount: f"/dev/mapper/{mapping}" for mount, mapping in _ENCRYPTED_MOUNTS.items()
    }
