"""
Suite of integration tests for the non-default options: everything `test_lvm_layout.py` leaves as `keystone init`
generates it, this scenario changes, so one more VM covers them all. `keystone init` generates the LVM layout, so this
scenario uses the standard layout and turns on every other non-default option too. In UEFI, installed twice to check
that the second install changes nothing, and booted twice.

- Disks: the standard layout (one partition per mount point, no LVM), encrypted, with a separate 4 GiB `/var`. The
  root partition is unlocked at boot by typing the passphrase; swap, `/var` and `/home` are unlocked from a keyfile
  on the root filesystem, through `/etc/crypttab`.
- System: a root password, zsh as the user's shell, a domain, classic interface names (`eth0`), a Wi-Fi profile,
  root login over SSH with keys only, manual video drivers, extra packages and paru.
- Config: split in several files (ADR-0002). The host imports part of its network settings, and the extra packages come
  from `hosts/common`, which also sets a shell that the host overrides.
"""

import shlex
import time
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from keystone.scaffold import hash_password
from tests.fixtures import GIB, LIVE_REPO
from tests.fixtures.sandbox import Firmware, KeystoneSandbox, Scenario, VmFactory, changed_tasks

pytestmark = pytest.mark.integration

_KEYFILE = "/etc/cryptsetup-keys.d/non-root.key"

_ENCRYPTED_MOUNTS = {"/": "crypt_root", "/var": "crypt_var", "/home": "crypt_home"}
"""Mount point of each encrypted partition, and the name of its LUKS mapping."""

_DOMAIN = "keystone.test"
_VIDEO_DRIVER = "vulkan-swrast"
_EXTRA_PACKAGE = "htop"
_WIFI_TIMEOUT = 30

_COMMON_CONFIG = f"""\
system:
  user:
    shell: fish
packages:
  extra: [{_EXTRA_PACKAGE}]
"""
"""`hosts/common/config.yml`. The host sets another shell, which wins, and an empty `extra`, which adds up."""

_NETWORK_CONFIG = f"""\
network:
  domain: {_DOMAIN}
  default_if_names: true
"""
"""A file the host imports, with settings taken out of its `config.yml`: two files of a host can't set the same one."""

_WIFI_SSID = " Café\\☕/x;y'{{7*6}}"
"""An SSID with every character that needs care: a leading space and `\\` (escaped in the profile's id), non-ASCII
(written as bytes), `/` (escaped in the file name), `;` and `'` (a list separator and a quote), and Jinja, which must
reach the system as written rather than as `42` (https://github.com/jcorgue/keystone/issues/136)."""
_WIFI_PROFILE_PATH = "/etc/NetworkManager/system-connections/ Café\\☕%2Fx;y'{{7*6}}.nmconnection"
"""Written out rather than computed with keystone's own helper, so that a wrong escape fails here."""

# ----------------------
# Fixtures
# ----------------------


@dataclass
class StandardInstall:
    """
    The installed system, booted from its disk and unlocked, the output of the second install, and the root password
    hash it was configured with.
    """

    vm: KeystoneSandbox
    second_run: str
    root_password_hash: str


@pytest.fixture(scope="module")
def scenario() -> Scenario:
    """
    The default answers, encrypted, with the Wi-Fi profile for an SSID that needs escaping and paru on: the only
    scenario that installs paru.
    """
    return Scenario(encrypted=True, wifi=True, wifi_ssid=_WIFI_SSID, install_paru=True)


@pytest.fixture(scope="module")
def standard(make_vm: VmFactory, scenario: Scenario) -> Iterator[StandardInstall]:
    """
    Install the standard layout with encryption and a 4 GiB `/var`, and every other non-default option, twice in the
    same ISO session, then boot from disk and unlock it.

    The video drivers are set by hand over what `init` detected in the VM (QEMU's GPU, `auto`). The config is split in
    `config.yml`, a file it imports and `hosts/common`.
    """
    host_dir = f"{LIVE_REPO}/hosts/{scenario.host}"
    common_dir = f"{LIVE_REPO}/hosts/common"
    config_file = f"{host_dir}/config.yml"
    root_password_hash = hash_password("keystone-root-test")
    with make_vm("standard") as vm:
        vm.prepare(scenario, Firmware.UEFI)
        vm.replace_in_file(config_file, "layout: lvm", "layout: standard")
        vm.replace_in_file(config_file, "var: null", "var: 4 GiB")
        for old, new in [
            ("root_password: null", f'root_password: "{root_password_hash}"'),
            ("shell: bash", "shell: zsh"),
            ("domain: null", ""),
            ("default_if_names: false", ""),
            ("mode: auto", "mode: manual"),
            ("    packages: #", f"    packages: [{_VIDEO_DRIVER}] #"),
            ("\nstorage:\n", "\nimports: [network.yml]\n\nstorage:\n"),
        ]:
            vm.replace_in_file(config_file, old, new)
        vm.run(f"cat > {host_dir}/network.yml", stdin=_NETWORK_CONFIG)
        vm.run(f"mkdir {common_dir} && cat > {common_dir}/config.yml", stdin=_COMMON_CONFIG)
        vm.enable_root_ssh(scenario.host)
        vm.commit("Use every non-default option")

        result = vm.install(scenario)
        assert result.returncode == 0, result.stdout + result.stderr
        # Make a second install to later test idempotency (test_second_install_changes_nothing)
        result = vm.install(scenario)
        assert result.returncode == 0, result.stdout + result.stderr

        vm.boot_from_disk(Firmware.UEFI, scenario)
        yield StandardInstall(vm, second_run=result.stdout, root_password_hash=root_password_hash)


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
    Test that `/etc/crypttab` unlocks swap, `/var` and `/home`, and only them, with the keyfile; root is unlocked by
    the initramfs, not by crypttab.
    """
    vm = standard.vm
    entries = {}
    for line in vm.run("cat /etc/crypttab", sudo=True).stdout.splitlines():
        fields = line.split()
        if fields and not fields[0].startswith("#"):
            entries[fields[0]] = fields[2]

    assert entries == {"crypt_swap": _KEYFILE, "crypt_var": _KEYFILE, "crypt_home": _KEYFILE}


def test_keyfile_is_readable_by_root_only(standard: StandardInstall):
    """
    Test that the keyfile, which unlocks `/var` and `/home` without a passphrase, is owned by root and readable by
    no one else.
    """
    assert standard.vm.run(f"stat --format='%U %a' {_KEYFILE}", sudo=True).stdout.strip() == "root 400"


def test_swap_is_active(standard: StandardInstall):
    """
    Test that exactly one swap device is in use at boot, and that it is the LUKS mapping of the 8 GiB partition
    `keystone init` configures, so memory paged out to it is never written to the disk in plaintext.

    Compares the partition under the mapping: the mapping is smaller by the LUKS header.
    """
    vm = standard.vm
    devices = vm.run("swapon --show=NAME --noheadings").stdout.split()

    assert [vm.device_chain(device, "TYPE") for device in devices] == [["crypt", "part", "disk"]]
    assert int(vm.device_chain(devices[0], "SIZE")[1]) == 8 * GIB


# ----------------------
# System config
# ----------------------


def test_root_password(standard: StandardInstall):
    """
    Test that root's password is the configured hash, as given: keystone stores it, never hashes it again.
    """
    shadow = standard.vm.run("getent shadow root", sudo=True).stdout

    assert shadow.split(":")[1] == standard.root_password_hash


def test_user_shell(standard: StandardInstall, scenario: Scenario):
    """
    Test that the user logs in with the shell the host sets, zsh, not the one in `hosts/common`. keystone installs it,
    since it isn't in the base system.
    """
    assert standard.vm.run(f"getent passwd {scenario.user}").stdout.strip().endswith(":/usr/bin/zsh")


def test_domain(standard: StandardInstall, scenario: Scenario):
    """
    Test that `/etc/hosts` resolves the hostname, set in `config.yml`, with the domain, set in the file it imports.
    """
    hostname = scenario.hostname or scenario.host

    assert f"127.0.1.1 {hostname} {hostname}.{_DOMAIN}" in standard.vm.run("cat /etc/hosts").stdout.splitlines()


def test_classic_interface_names(standard: StandardInstall):
    """
    Test that with `default_if_names` the kernel names the network interface `eth0`, not a predictable name.
    """
    vm = standard.vm

    assert "net.ifnames=0" in vm.run("cat /proc/cmdline").stdout.split()
    assert vm.run("test -e /sys/class/net/eth0", check=False).returncode == 0


def test_ssh_root_login_needs_a_key(standard: StandardInstall):
    """
    Test that the SSH server lets root in with a key only, as configured (`prohibit-password`).

    `sshd -T` prints `prohibit-password` under its older name, `without-password`, in some OpenSSH versions.
    """
    config = standard.vm.run("sshd -T", sudo=True).stdout.lower().splitlines()

    assert {"permitrootlogin prohibit-password", "permitrootlogin without-password"} & set(config)


def test_root_logs_in_with_its_key(standard: StandardInstall):
    """
    Test that root logs in over SSH with its own key (`ssh_root_key`, the VM's key here).
    """
    assert standard.vm.run("id -un", user="root").stdout.strip() == "root"


# ----------------------
# Packages
# ----------------------


@pytest.mark.parametrize("package", [_VIDEO_DRIVER, _EXTRA_PACKAGE])
def test_package_is_installed(standard: StandardInstall, package: str):
    """
    Test that the manual video drivers and the extra packages, which come from `hosts/common`, are installed.
    """
    assert standard.vm.run(f"pacman -Q {package}", check=False).returncode == 0


def test_paru_runs(standard: StandardInstall):
    """
    Test that paru, installed from the AUR (paru-bin) during the install, runs for the user.
    """
    assert standard.vm.run("paru --version", check=False).returncode == 0


# ----------------------
# Wi-Fi
# ----------------------


def test_wifi_profile(standard: StandardInstall, scenario: Scenario):
    """
    Test that the Wi-Fi profile is written under its escaped name, readable by root only, without the passphrase in
    clear (keystone stores the PSK derived from it), and that NetworkManager reads back the configured SSID as both
    its name and its SSID.
    """
    vm = standard.vm
    path = shlex.quote(_WIFI_PROFILE_PATH)
    profile = vm.run(f"cat {path}", sudo=True).stdout
    # `--escape no`: the SSID holds a backslash, which terse output would escape
    loaded = vm.run("nmcli --escape no --get-values NAME,FILENAME connection show").stdout.splitlines()
    fields = "connection.id,802-11-wireless.ssid"
    values = vm.run(
        f"nmcli --escape no --get-values {fields} connection show id {shlex.quote(_WIFI_SSID)}"
    ).stdout.splitlines()

    assert scenario.wifi_passphrase not in profile
    assert vm.run(f"stat --format='%U %a' {path}", sudo=True).stdout.strip() == "root 600"
    assert f"{_WIFI_SSID}:{_WIFI_PROFILE_PATH}" in loaded
    assert values == [_WIFI_SSID, _WIFI_SSID]


def test_wifi_interface_is_usable(standard: StandardInstall, scenario: Scenario):
    """
    Test that NetworkManager loads the profile and can drive a Wi-Fi interface, simulated with `mac80211_hwsim`:
    the interface becomes `disconnected` (ready, with no network in range), not `unavailable`, which would mean a
    missing piece such as the supplicant.

    No access point exists, so the connection itself isn't tested.
    """
    vm = standard.vm
    vm.run("modprobe mac80211_hwsim radios=1", sudo=True)
    # NetworkManager picks the new interface up asynchronously, through transitional states
    deadline = time.monotonic() + _WIFI_TIMEOUT
    devices = vm.run("nmcli --terse --fields TYPE,STATE device").stdout.splitlines()
    while "wifi:disconnected" not in devices and time.monotonic() < deadline:
        time.sleep(1)
        devices = vm.run("nmcli --terse --fields TYPE,STATE device").stdout.splitlines()
    connections = vm.run("nmcli --escape no --get-values NAME connection show").stdout.splitlines()

    assert "wifi:disconnected" in devices, devices
    assert scenario.wifi_ssid in connections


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

    vm.boot_from_disk(Firmware.UEFI, scenario)

    vm.assert_system_running()
    assert {mount: vm.mount_source(mount) for mount in _ENCRYPTED_MOUNTS} == {
        mount: f"/dev/mapper/{mapping}" for mount, mapping in _ENCRYPTED_MOUNTS.items()
    }
