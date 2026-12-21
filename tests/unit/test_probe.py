"""
Suite of tests for the live-system probes in `probe`.
"""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from keystone import probe
from keystone.exceptions import PackageDatabasesMissing, ProbeFailed, ProbeToolMissing, VolumeGroupsUnreadable
from tests.fixtures import (
    GIB,
    IW_DEV_OUTPUT,
    LOCALE_GEN,
    LSBLK_DISKS_OUTPUT,
    LSBLK_OUTPUT,
    LSBLK_SIZES_OUTPUT,
    LSPCI_OUTPUT,
    MIB,
)

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def fake_run(monkeypatch) -> Callable[..., list[dict]]:
    """
    Factory that replaces `subprocess.run` in `probe` with a fake.

    The fake returns a `CompletedProcess` with the given output, or raises `exc` if set. With `cmd`, it fails the test
    if the probe runs another command line: the canned output only means something for the command it came from (e.g.
    sizes in bytes for `lsblk -b`). Every probe must capture the tool's output as text, so nothing leaks to the
    terminal. It records every call's arguments, so tests can assert on the rest of them.
    """

    def _install(
        cmd: list[str] | None = None,
        stdout: str = "",
        stderr: str = "",
        returncode: int = 0,
        exc: Exception | None = None,
    ) -> list[dict]:
        calls = []

        def _run(actual, **kwargs):
            calls.append({"cmd": actual, **kwargs})
            assert cmd is None or actual == cmd, f"ran {actual}, expected {cmd}"
            assert kwargs.get("capture_output") is True and kwargs.get("text") is True, "output not captured as text"
            if exc is not None:
                raise exc
            if kwargs.get("check") and returncode != 0:
                raise subprocess.CalledProcessError(returncode, actual, stdout, stderr)
            return subprocess.CompletedProcess(actual, returncode, stdout, stderr)

        monkeypatch.setattr("keystone.probe.subprocess.run", _run)
        return calls

    return _install


@pytest.fixture
def fake_commands(monkeypatch) -> Callable[[dict[str, str]], list[list[str]]]:
    """
    Factory that replaces `subprocess.run` in `probe` with a fake for probes that run several commands.

    Each command line, joined with spaces, maps to its stdout; a command line missing from the mapping fails the test.
    It records every command line run.
    """

    def _install(outputs: dict[str, str]) -> list[list[str]]:
        calls = []

        def _run(cmd, **kwargs):
            calls.append(cmd)
            assert kwargs.get("capture_output") is True and kwargs.get("text") is True, "output not captured as text"
            assert " ".join(cmd) in outputs, f"unexpected command {cmd}"
            return subprocess.CompletedProcess(cmd, 0, outputs[" ".join(cmd)], "")

        monkeypatch.setattr("keystone.probe.subprocess.run", _run)
        return calls

    return _install


@pytest.fixture
def lsblk_output() -> str:
    """
    Output of `lsblk -J -o NAME,PATH` with a disk with children, a loop device and an NVMe disk.
    """
    return LSBLK_OUTPUT.read_text()


@pytest.fixture
def lsblk_sizes_output() -> str:
    """
    Output of `lsblk -J -b -o PATH,SIZE` where `/dev/vda` is 100 GiB and `/dev/sr0` has no size.
    """
    return LSBLK_SIZES_OUTPUT.read_text()


@pytest.fixture
def zoneinfo_root(monkeypatch, tmp_path) -> Path:
    """
    Fake `/usr/share/zoneinfo` with a single region file and a region directory.
    """
    root = tmp_path / "zoneinfo"
    (root / "Europe").mkdir(parents=True)
    (root / "Europe" / "Madrid").write_text("TZif")
    monkeypatch.setattr(probe, "_ZONEINFO_ROOT", root)
    return root


@pytest.fixture
def sync_dir(monkeypatch, tmp_path) -> Path:
    """
    Empty fake `/var/lib/pacman/sync`.
    """
    path = tmp_path / "sync"
    path.mkdir()
    monkeypatch.setattr(probe, "_PACMAN_SYNC_DIR", path)
    return path


@pytest.fixture
def synced(sync_dir) -> Path:
    """
    Fake `/var/lib/pacman/sync` with a downloaded database, as after `pacman -Sy`.
    """
    (sync_dir / "core.db").touch()
    return sync_dir


# ----------------------
# Tests - marker files
# ----------------------


@pytest.mark.parametrize(
    "attribute, function",
    [
        ("_ARCHISO_ROOT", probe.is_archiso),
        ("_EFI_CHECK_FILE", probe.is_boot_efi),
        ("DISK_SENTINEL", probe.disk_setup_done),
    ],
)
@pytest.mark.parametrize("exists", [True, False])
def test_marker_file_checks(monkeypatch, tmp_path, attribute, function, exists):
    """
    Test that the ISO, UEFI and disk sentinel checks report whether their marker path exists.
    """
    marker = tmp_path / "marker"
    if exists:
        marker.touch()
    monkeypatch.setattr(probe, attribute, marker)

    assert function() is exists


def test_disk_sentinel_lives_in_run():
    """
    Test that the disk sentinel is under /run, so it only lasts one ISO session.
    """
    assert probe.DISK_SENTINEL.is_relative_to("/run")


# ----------------------
# Tests - env_var
# ----------------------


def test_env_var_returns_value(monkeypatch):
    """
    Test that `env_var` returns the value of a set variable.
    """
    monkeypatch.setenv("KEYSTONE_TEST_VAR", "value")
    assert probe.env_var("KEYSTONE_TEST_VAR") == "value"


@pytest.mark.parametrize("value", [None, ""])
def test_env_var_unset_or_empty_is_none(monkeypatch, value):
    """
    Test that `env_var` treats an unset and an empty variable alike.
    """
    if value is None:
        monkeypatch.delenv("KEYSTONE_TEST_VAR", raising=False)
    else:
        monkeypatch.setenv("KEYSTONE_TEST_VAR", value)

    assert probe.env_var("KEYSTONE_TEST_VAR") is None


# ----------------------
# Tests - disk_kernel_path
# ----------------------


def test_disk_kernel_path_follows_links(tmp_path):
    """
    Test that a link, even through another link, resolves to the kernel's path of the disk, whether it exists or not.
    """
    (tmp_path / "wwn-0x5000").symlink_to("/dev/sda")
    (tmp_path / "ata-ST1000_W9AKN1YJ").symlink_to(tmp_path / "wwn-0x5000")

    assert probe.disk_kernel_path(str(tmp_path / "ata-ST1000_W9AKN1YJ")) == "/dev/sda"


@pytest.mark.parametrize("device", ["/dev/vda", "/dev/does-not-exist"])
def test_disk_kernel_path_keeps_kernel_paths(device):
    """
    Test that a path that isn't a link, or doesn't exist, is kept as it is.
    """
    assert probe.disk_kernel_path(device) == device


@pytest.fixture
def vda_link(tmp_path) -> str:
    """
    A by-id style link to `/dev/vda`, the disk of the canned lsblk outputs.
    """
    link = tmp_path / "virtio-keystone-test"
    link.symlink_to("/dev/vda")
    return str(link)


# ----------------------
# Tests - disk_exists
# ----------------------


@pytest.mark.parametrize(
    "device, expected",
    [
        ("/dev/vda", True),
        ("/dev/nvme0n1", True),
        ("/dev/loop0", True),
        ("/dev/sdz", False),
        ("vda", False),
    ],
)
def test_disk_exists(fake_run, lsblk_output, device, expected):
    """
    Test that `disk_exists` matches top-level block devices by full path.
    """
    fake_run(["lsblk", "-J", "-o", "NAME,PATH"], stdout=lsblk_output)
    assert probe.disk_exists(device) is expected


def test_disk_exists_through_link(fake_run, lsblk_output, vda_link):
    """
    Test that a disk given by a link is found under the kernel's path lsblk reports.
    """
    fake_run(stdout=lsblk_output)
    assert probe.disk_exists(vda_link) is True


def test_disk_exists_ignores_partitions(fake_run, lsblk_output):
    """
    Test that a partition is not accepted as a disk: lsblk lists it as a child, not as a block device.
    """
    fake_run(stdout=lsblk_output)
    assert probe.disk_exists("/dev/vda1") is False


# ----------------------
# Tests - disk_usable_space
# ----------------------


@pytest.mark.parametrize(
    "is_encrypted, is_lvm, reserved_mib",
    [
        (False, False, 2),  # 1 MiB start offset + 1 MiB GPT backup
        (True, False, 2),  # Standard layout: each LUKS header comes out of its own partition
        (False, True, 2 + 4),  # + one LVM physical extent
        (True, True, 2 + 4 + 16),  # + the LUKS container holding the PV
    ],
)
def test_disk_usable_space_reserves(fake_run, lsblk_sizes_output, is_encrypted, is_lvm, reserved_mib):
    """
    Test that `disk_usable_space` subtracts the reserves each layout needs from the disk size.
    """
    fake_run(["lsblk", "-J", "-b", "-o", "PATH,SIZE"], stdout=lsblk_sizes_output)
    assert probe.disk_usable_space("/dev/vda", is_encrypted, is_lvm) == 100 * GIB - reserved_mib * MIB


def test_disk_usable_space_through_link(fake_run, lsblk_sizes_output, vda_link):
    """
    Test that a disk given by a link gets the size lsblk reports under its kernel's path.
    """
    fake_run(stdout=lsblk_sizes_output)
    assert probe.disk_usable_space(vda_link, False, False) == 100 * GIB - 2 * MIB


@pytest.mark.parametrize("device", ["/dev/sdz", "/dev/sr0", "/dev/vda1"])
def test_disk_usable_space_unknown_or_sizeless_device(fake_run, lsblk_sizes_output, device):
    """
    Test that a missing device, a device without size and a partition all report 0 bytes.
    """
    fake_run(stdout=lsblk_sizes_output)
    assert probe.disk_usable_space(device, False, False) == 0


def test_list_disks_only_targets(fake_run):
    """
    Test that only installable disks are listed, in lsblk order: no loop, optical, zram, floppy or media-less device,
    and never the USB stick the ISO booted from.
    """
    fake_run(
        ["lsblk", "--json", "--list", "--bytes", "--output", "NAME,PKNAME,PATH,SIZE,MODEL,TYPE,MOUNTPOINTS"],
        stdout=LSBLK_DISKS_OUTPUT.read_text(),
    )

    assert probe.list_disks() == [
        probe.Disk(path="/dev/vda", size=64 * GIB, model=None),
        probe.Disk(path="/dev/nvme0n1", size=512110190592, model="Samsung SSD 980"),
    ]


# ----------------------
# Tests - list_volume_groups
# ----------------------

_PVS = "pvs --noheadings --separator ; --options pv_name,vg_name"
_LSBLK_INVERSE = "lsblk --inverse --list --noheadings --paths --output PATH,TYPE"


def test_list_volume_groups(fake_commands):
    """
    Test that every volume group maps to the disks under its physical volumes, through partitions, LUKS mappings and
    RAID arrays, and that physical volumes without a volume group are left out.
    """
    calls = fake_commands(
        {
            _PVS: "  /dev/sda2;vg0\n  /dev/sda3;vg0\n  /dev/mapper/crypt_lvm_pv;data\n  /dev/md0;raid\n  /dev/sdf;\n",
            f"{_LSBLK_INVERSE} /dev/sda2": "/dev/sda2 part\n/dev/sda disk\n",
            f"{_LSBLK_INVERSE} /dev/sda3": "/dev/sda3 part\n/dev/sda disk\n",
            # Not necessarily in chain order: lsblk lists the disk before its partition on a real LVM-on-partition chain
            f"{_LSBLK_INVERSE} /dev/mapper/crypt_lvm_pv": (
                "/dev/mapper/crypt_lvm_pv crypt\n/dev/sdb disk\n/dev/sdb2 part\n"
            ),
            f"{_LSBLK_INVERSE} /dev/md0": (
                "/dev/md0 raid1\n/dev/sdc1 part\n/dev/sdc disk\n/dev/sdd1 part\n/dev/sdd disk\n"
            ),
        }
    )

    assert probe.list_volume_groups() == {
        "vg0": {"/dev/sda"},
        "data": {"/dev/sdb"},
        "raid": {"/dev/sdc", "/dev/sdd"},
    }
    assert ["lsblk", "--inverse", "--list", "--noheadings", "--paths", "--output", "PATH,TYPE", "/dev/sdf"] not in calls


def test_list_volume_groups_without_lvm(fake_run):
    """
    Test that a machine without LVM installed has no volume groups.
    """
    fake_run(exc=FileNotFoundError("pvs"))
    assert probe.list_volume_groups() == {}


def test_list_volume_groups_pvs_fails(fake_run):
    """
    Test that a failing `pvs` (e.g. not run as root) raises with its stderr instead of reporting no volume groups.
    """
    fake_run(returncode=5, stderr="  WARNING: Running as a non-root user.\n")

    with pytest.raises(VolumeGroupsUnreadable) as exc_info:
        probe.list_volume_groups()
    assert exc_info.value.command[0] == "pvs"
    assert exc_info.value.returncode == 5
    assert "non-root user" in exc_info.value.stderr


# ----------------------
# Tests - list_crypt_devices
# ----------------------


def test_list_crypt_devices(fake_commands):
    """
    Test that the LUKS containers on a disk are listed at any depth, in lsblk order, and nothing else is.
    """
    fake_commands(
        {
            "lsblk --list --noheadings --paths --output PATH,TYPE /dev/sda": (
                "/dev/sda disk\n/dev/sda1 part\n/dev/sda2 part\n/dev/mapper/crypt_lvm_pv crypt\n"
                "/dev/mapper/vg0-lv_root lvm\n/dev/mapper/vg0-lv_data lvm\n/dev/mapper/crypt_data crypt\n"
            ),
        }
    )

    assert probe.list_crypt_devices("/dev/sda") == ["/dev/mapper/crypt_lvm_pv", "/dev/mapper/crypt_data"]


def test_list_crypt_devices_none(fake_commands):
    """
    Test that a disk without LUKS containers, e.g. a blank one, has none.
    """
    fake_commands({"lsblk --list --noheadings --paths --output PATH,TYPE /dev/sda": "/dev/sda disk\n"})
    assert probe.list_crypt_devices("/dev/sda") == []


# ----------------------
# Tests - disk_ptuuid
# ----------------------

BLKID_PTUUID = ["blkid", "--probe", "--match-tag", "PTUUID", "--output", "value", "/dev/sda"]


@pytest.mark.parametrize(
    "stdout, expected",
    [
        ("5f3c9a1e-7b2d-4e8f-9c61-0a4d2b7e1f33\n", "5f3c9a1e-7b2d-4e8f-9c61-0a4d2b7e1f33"),
        ("c6c05edf\n", "c6c05edf"),
        ("", None),
    ],
    ids=["gpt", "msdos", "filesystem-without-table"],
)
def test_disk_ptuuid(fake_run, stdout, expected):
    """
    Test that the identifier of a GPT or msdos label is read from the disk, and a disk with a filesystem but no
    partition table has none.
    """
    fake_run(cmd=BLKID_PTUUID, stdout=stdout)
    assert probe.disk_ptuuid("/dev/sda") == expected


def test_disk_ptuuid_nothing_found(fake_run):
    """
    Test that a disk without any signature, or a missing one, has no identifier: blkid exits 2 without an error.
    """
    fake_run(cmd=BLKID_PTUUID, returncode=2)
    assert probe.disk_ptuuid("/dev/sda") is None


@pytest.mark.parametrize("returncode", [2, 4], ids=["unreadable", "usage"])
def test_disk_ptuuid_fails(fake_run, returncode):
    """
    Test that a disk blkid can't read (exit 2, with an error) or another failure raises instead of reporting no
    identifier.
    """
    fake_run(cmd=BLKID_PTUUID, returncode=returncode, stderr="blkid: error: /dev/sda: Permission denied\n")

    with pytest.raises(ProbeFailed) as exc_info:
        probe.disk_ptuuid("/dev/sda")

    assert exc_info.value.command == BLKID_PTUUID
    assert exc_info.value.returncode == returncode


# ----------------------
# Tests - disk_stable_path
# ----------------------


@pytest.fixture
def disk_links(monkeypatch, tmp_path) -> Callable[[dict[str, list[str]]], Path]:
    """
    Factory for a fake `/dev/disk`: each directory (`by-id`, `by-path`) gets links to devices under a fake `/dev`.

    Returns the fake `/dev`, where the devices the links point to are created.
    """

    def _install(links: dict[str, list[str]]) -> Path:
        dev = tmp_path / "dev"
        dev.mkdir()
        for directory, names in links.items():
            (dev / "disk" / directory).mkdir(parents=True)
            for name in names:
                link, target = name.split(" -> ")
                (dev / target).touch()
                (dev / "disk" / directory / link).symlink_to(Path("..", "..", target))
        monkeypatch.setattr(probe, "_DISK_BY_ID", dev / "disk" / "by-id")
        monkeypatch.setattr(probe, "_DISK_BY_PATH", dev / "disk" / "by-path")
        return dev

    return _install


@pytest.mark.parametrize(
    "links, expected",
    [
        (["wwn-0x5000c500d0444561 -> sda", "ata-ST1000_W9AKN1YJ -> sda"], "ata-ST1000_W9AKN1YJ"),
        (
            [
                "nvme-eui.0025385b71b0e1a2 -> nvme0n1",
                "nvme-nvme.1987-3230 -> nvme0n1",
                "nvme-Force_MP510_2008_1 -> nvme0n1",
                "nvme-Force_MP510_2008 -> nvme0n1",
            ],
            "nvme-Force_MP510_2008",
        ),
        (["wwn-0x5000c500d0444561 -> sda"], "wwn-0x5000c500d0444561"),
    ],
    ids=["ata-over-wwn", "nvme-model-serial", "only-wwn"],
)
def test_disk_stable_path_prefers_readable_by_id(disk_links, links, expected):
    """
    Test that the by-id link named after the model and serial wins over the world-wide identifiers, which are only
    used when there is nothing else.
    """
    dev = disk_links({"by-id": links})
    device = links[0].split(" -> ")[1]

    assert probe.disk_stable_path(str(dev / device)) == str(dev / "disk" / "by-id" / expected)


def test_disk_stable_path_ignores_other_devices(disk_links):
    """
    Test that links to the disk's partitions or to other disks are never picked.
    """
    dev = disk_links({"by-id": ["ata-A_1-part1 -> sda1", "ata-B_2 -> sdb", "ata-A_1 -> sda"]})
    assert probe.disk_stable_path(str(dev / "sda")) == str(dev / "disk" / "by-id" / "ata-A_1")


def test_disk_stable_path_from_a_link(disk_links):
    """
    Test that a disk given by one of its links resolves to the readable one.
    """
    dev = disk_links({"by-id": ["wwn-0x5000 -> sda", "ata-A_1 -> sda"]})
    assert probe.disk_stable_path(str(dev / "disk" / "by-id" / "wwn-0x5000")) == str(dev / "disk" / "by-id" / "ata-A_1")


def test_disk_stable_path_falls_back_to_by_path(disk_links):
    """
    Test that a disk without a by-id link, e.g. a virtio disk without a serial, gets its by-path link.
    """
    dev = disk_links({"by-id": ["virtio-OTHER -> vdb"], "by-path": ["pci-0000:00:04.0 -> vda"]})
    assert probe.disk_stable_path(str(dev / "vda")) == str(dev / "disk" / "by-path" / "pci-0000:00:04.0")


def test_disk_stable_path_none(disk_links):
    """
    Test that a disk udev made no link to, or a machine without `/dev/disk/by-id`, has no stable path.
    """
    dev = disk_links({"by-path": ["pci-0000:00:05.0 -> vdb"]})
    (dev / "vda").touch()

    assert probe.disk_stable_path(str(dev / "vda")) is None


# ----------------------
# Tests - locale, timezone and keymap
# ----------------------


@pytest.mark.parametrize(
    "locale, expected",
    [
        ("en_US.UTF-8", True),
        ("es_ES.UTF-8", True),
        ("en_US", True),
        ("de_DE.UTF-8", True),
        ("xx_XX.UTF-8", False),
        ("en_US.UTF", False),  # Prefix of a listed locale
        ("US.UTF-8", False),  # Suffix of a listed locale
        ("UTF-8", False),  # The charset column, not a locale
        ("es_ES.UTF-8 UTF-8", False),  # The whole line
        ("Configuration", False),  # A word from the header comment
        ("en_US.UTF.8", False),  # The dot must not act as a regex wildcard
    ],
)
def test_locale_exists(monkeypatch, locale, expected):
    """
    Test that a locale listed in locale.gen counts, commented out (locale-gen uncomments it later) or not, and only by
    its whole name, never a fragment of the file.
    """
    monkeypatch.setattr(probe, "_LOCALE_GEN", LOCALE_GEN)
    assert probe.locale_exists(locale) is expected


def test_locale_exists_without_locale_gen(monkeypatch, tmp_path):
    """
    Test that every locale is rejected when locale.gen doesn't exist.
    """
    monkeypatch.setattr(probe, "_LOCALE_GEN", tmp_path / "missing")
    assert probe.locale_exists("en_US.UTF-8") is False


@pytest.mark.parametrize(
    "region, expected",
    [
        ("Europe/Madrid", True),
        ("Europe/Atlantis", False),
        ("Europe", False),  # A directory, not a zone
    ],
)
def test_timezone_exists(zoneinfo_root, region, expected):
    """
    Test that `timezone_exists` accepts only existing zone files.
    """
    assert probe.timezone_exists(region) is expected


@pytest.mark.parametrize("relative", [False, True])
def test_current_timezone(monkeypatch, tmp_path, zoneinfo_root, relative):
    """
    Test that the timezone is read from the `/etc/localtime` symlink, absolute or relative (`../usr/...`).
    """
    etc = tmp_path / "etc"
    etc.mkdir()
    zone = zoneinfo_root / "Europe" / "Madrid"
    (etc / "localtime").symlink_to(Path("..", zone.relative_to(tmp_path)) if relative else zone)
    monkeypatch.setattr(probe, "_LOCALTIME", etc / "localtime")

    assert probe.current_timezone() == "Europe/Madrid"


@pytest.mark.parametrize("kind", ["missing", "file", "elsewhere"])
def test_current_timezone_unknown(monkeypatch, tmp_path, kind):
    """
    Test that no timezone is reported when `/etc/localtime` is missing, a plain file or a symlink outside zoneinfo.
    """
    localtime = tmp_path / "localtime"
    if kind == "file":
        localtime.write_text("TZif")
    elif kind == "elsewhere":
        localtime.symlink_to("/opt/zones/Europe/Madrid")
    monkeypatch.setattr(probe, "_LOCALTIME", localtime)

    assert probe.current_timezone() is None


@pytest.mark.parametrize(
    "content, expected",
    [
        ("KEYMAP=es\n", "es"),
        ('FONT=ter-132n\nKEYMAP="de-latin1"\n', "de-latin1"),
        ("KEYMAP = us \n", "us"),
        ("FONT=ter-132n\n", None),
        ("KEYMAP=\n", None),
    ],
)
def test_current_keymap(monkeypatch, tmp_path, content, expected):
    """
    Test that the keymap is the `KEYMAP` value of vconsole.conf, unquoted, or None when it's not set.
    """
    vconsole = tmp_path / "vconsole.conf"
    vconsole.write_text(content)
    monkeypatch.setattr(probe, "_VCONSOLE_CONF", vconsole)

    assert probe.current_keymap() == expected


def test_current_keymap_without_vconsole(monkeypatch, tmp_path):
    """
    Test that no keymap is reported without vconsole.conf, as on the live ISO.
    """
    monkeypatch.setattr(probe, "_VCONSOLE_CONF", tmp_path / "missing")
    assert probe.current_keymap() is None


@pytest.mark.parametrize("keymap, expected", [("us", True), ("es", True), ("u", False), ("dvorak", False)])
def test_keymap_exists(fake_run, keymap, expected):
    """
    Test that `keymap_exists` matches whole lines of `localectl list-keymaps`.
    """
    fake_run(["localectl", "list-keymaps"], stdout="de\nes\nus\n")
    assert probe.keymap_exists(keymap) is expected


# ----------------------
# Tests - wifi_interface
# ----------------------


def test_wifi_interface_found(fake_run):
    """
    Test that `wifi_interface` returns the interface name `iw dev` reports.
    """
    fake_run(["iw", "dev"], stdout=IW_DEV_OUTPUT.read_text())
    assert probe.wifi_interface() == "wlan0"


def test_wifi_interface_first_of_many(fake_run):
    """
    Test that `wifi_interface` returns the first interface when there are several.
    """
    fake_run(stdout="phy#1\n\tInterface wlp3s0\nphy#0\n\tInterface wlan0\n")
    assert probe.wifi_interface() == "wlp3s0"


def test_wifi_interface_none_found(fake_run):
    """
    Test that `wifi_interface` returns None when `iw dev` lists no interface.
    """
    fake_run(stdout="")
    assert probe.wifi_interface() is None


# ----------------------
# Tests - package_version
# ----------------------


@pytest.mark.parametrize(
    "pkgver, expected",
    [("0.1.0-1", "0.1.0"), ("1:2.0.3-12", "2.0.3"), ("0.2.0.r5.gabc123-1", "0.2.0.r5.gabc123")],
)
def test_package_version(fake_run, tmp_path, pkgver, expected):
    """
    Test that the version is read from the package's `.PKGINFO`, without its epoch and release.
    """
    package = tmp_path / "keystone.pkg.tar.zst"
    package.touch()
    fake_run(
        ["bsdtar", "-xOf", str(package), ".PKGINFO"], stdout=f"pkgname = keystone\npkgver = {pkgver}\narch = x86_64\n"
    )

    assert probe.package_version(package) == expected


def test_package_version_without_file(fake_run, tmp_path):
    """
    Test that a missing package is None, without running bsdtar.
    """
    calls = fake_run()

    assert probe.package_version(tmp_path / "missing.pkg.tar.zst") is None
    assert calls == []


@pytest.mark.parametrize("stdout, returncode", [("pkgname = keystone\n", 0), ("", 1)])
def test_package_version_unreadable(fake_run, tmp_path, stdout, returncode):
    """
    Test that a package bsdtar can't read, or whose `.PKGINFO` has no version, fails instead of passing for missing.
    """
    package = tmp_path / "keystone.pkg.tar.zst"
    package.touch()
    fake_run(stdout=stdout, returncode=returncode)

    with pytest.raises(ProbeFailed):
        probe.package_version(package)


# ----------------------
# Tests - pacman
# ----------------------


@pytest.mark.parametrize(
    "files, expected",
    [(["core.db"], True), ([], False), (["core.db.sig"], False), (["core.files"], False)],
)
def test_sync_dbs_present(sync_dir, files, expected):
    """
    Test that the sync databases count as present once any `.db` file exists, and as missing without one.
    """
    for name in files:
        (sync_dir / name).touch()
    assert probe._sync_dbs_present() is expected


def test_packages_not_found_empty_list_skips_pacman(fake_run):
    """
    Test that an empty list returns immediately, without running pacman.
    """
    calls = fake_run()

    assert probe.packages_not_found([]) == []
    assert calls == []


def test_packages_not_found_all_resolve(fake_run):
    """
    Test that no names are reported when pacman resolves all of them.
    """
    fake_run(stdout="neovim\ngit\n")
    assert probe.packages_not_found(["neovim", "git"]) == []


def test_packages_not_found_command(fake_run):
    """
    Test that pacman runs as `pacman -Sp` with a `--` separator and the C locale, so its output is parseable.
    """
    calls = fake_run(["pacman", "-Sp", "--print-format", "%n", "--", "neovim", "-bad"])
    probe.packages_not_found(["neovim", "-bad"])

    call = calls[0]
    assert call["env"]["LC_ALL"] == "C"
    assert call["check"] is False


def test_packages_not_found_keeps_environment(fake_run, monkeypatch):
    """
    Test that the C locale is added to the caller's environment, not replacing it.
    """
    monkeypatch.setenv("KEYSTONE_TEST_VAR", "kept")
    calls = fake_run()
    probe.packages_not_found(["neovim"])
    assert calls[0]["env"]["KEYSTONE_TEST_VAR"] == "kept"


@pytest.mark.parametrize(
    "stderr, expected",
    [
        ("error: target not found: foo\n", ["foo"]),
        ("error: target not found: foo\nerror: target not found: bar\n", ["foo", "bar"]),
        ("warning: something\nerror: target not found: lib32-foo\n", ["lib32-foo"]),
    ],
)
def test_packages_not_found_reports_missing(fake_run, synced, stderr, expected):
    """
    Test that every "target not found" name is reported, in pacman's order.
    """
    fake_run(stderr=stderr, returncode=1)
    assert probe.packages_not_found(["neovim", "foo", "bar", "lib32-foo"]) == expected


def test_packages_not_found_other_failure(fake_run, synced):
    """
    Test that a pacman failure without "target not found" raises, carrying pacman's command, exit code and message.
    """
    fake_run(stderr="error: failed to initialize alpm library\n", returncode=1)

    with pytest.raises(ProbeFailed) as exc_info:
        probe.packages_not_found(["neovim"])
    assert exc_info.value.command == ["pacman", "-Sp", "--print-format", "%n", "--", "neovim"]
    assert exc_info.value.returncode == 1
    assert "failed to initialize alpm library" in exc_info.value.stderr


def test_packages_not_found_without_sync_dbs(fake_run, sync_dir):
    """
    Test that names pacman can't resolve without its sync databases raise that the databases are missing, carrying
    pacman's failure: they say nothing about the names.
    """
    fake_run(stderr="error: target not found: neovim\n", returncode=1)

    with pytest.raises(PackageDatabasesMissing) as exc_info:
        probe.packages_not_found(["neovim"])
    assert (exc_info.value.command[:2], exc_info.value.returncode) == (["pacman", "-Sp"], 1)


def test_packages_not_found_resolved_without_checking_dbs(fake_run, sync_dir):
    """
    Test that names pacman resolves are accepted as they are: it resolved them, so the databases were there.
    """
    fake_run(stdout="neovim\n")
    assert probe.packages_not_found(["neovim"]) == []


def test_packages_not_found_pacman_missing(fake_run, sync_dir):
    """
    Test that a missing pacman binary raises with the package to install instead of a FileNotFoundError, even
    without sync databases: on a machine without pacman, that is the problem to report.
    """
    fake_run(exc=FileNotFoundError("pacman"))

    with pytest.raises(ProbeToolMissing) as exc_info:
        probe.packages_not_found(["neovim"])
    assert exc_info.value.package == "pacman"


# ----------------------
# Tests - GPUs
# ----------------------


def test_detect_gpus(fake_run):
    """
    Test that `detect_gpus` returns one (vendor, chip) per GPU, with the chip only for NVIDIA.
    """
    fake_run(["lspci", "-mm", "-nn"], stdout=LSPCI_OUTPUT.read_text())
    assert probe.detect_gpus() == [("intel", ""), ("nvidia", "TU117")]


@pytest.mark.parametrize(
    "pci_class",
    ["VGA compatible controller [0300]", "3D controller [0302]", "Display controller [0380]"],
)
def test_detect_gpus_display_classes(fake_run, pci_class):
    """
    Test that every display controller subclass counts as a GPU, including the 3D controllers of Optimus laptops.
    """
    fake_run(stdout=f'01:00.0 "{pci_class}" "NVIDIA Corporation [10de]" "GA107M [GeForce RTX 3050 Mobile] [25a2]"\n')
    assert probe.detect_gpus() == [("nvidia", "GA107")]


@pytest.mark.parametrize(
    "line",
    [
        '00:00.0 "Host bridge [0600]" "Intel Corporation [8086]" "Host Bridge [5914]"',
        '01:00.1 "Audio device [0403]" "NVIDIA Corporation [10de]" "TU104 HD Audio Controller [10f8]"',
        "malformed line",
    ],
)
def test_detect_gpus_ignores_other_devices(fake_run, line):
    """
    Test that devices outside the display class, even from a GPU vendor, and unparseable lines are ignored.
    """
    fake_run(stdout=f"{line}\n")
    assert probe.detect_gpus() == []


def test_detect_gpus_chip_only_from_device_name(fake_run):
    """
    Test that the chip is read from the device name, not from the subsystem fields.
    """
    fake_run(
        stdout=(
            '01:00.0 "VGA compatible controller [0300]" "NVIDIA Corporation [10de]" "Device [2c02]" '
            '-ra1 "Gigabyte [1458]" "GA102 OC [4144]"\n'
        )
    )
    assert probe.detect_gpus() == [("nvidia", "")]


@pytest.mark.parametrize(
    "line, expected",
    [
        ('"VGA compatible controller [0300]" "Advanced Micro Devices, Inc. [AMD/ATI]" "Navi 21"', [("amd", "")]),
        ('"VGA compatible controller [0300]" "Red Hat, Inc." "Virtio 1.0 GPU"', [("qemu", "")]),
        (
            '"VGA compatible controller [0300]" "InnoTek Systemberatung GmbH" "VirtualBox Graphics Adapter"',
            [("virtualbox", "")],
        ),
        ('"VGA compatible controller [0300]" "VMware" "SVGA II Adapter"', [("vmware", "")]),
        ('"VGA compatible controller [0300]" "Matrox Electronics Systems Ltd." "MGA G200e"', []),
    ],
)
def test_detect_gpus_vendors(fake_run, line, expected):
    """
    Test that each known vendor signature maps to its vendor, and an unknown one is ignored.
    """
    fake_run(stdout=f"00:02.0 {line}\n")
    assert probe.detect_gpus() == expected


@pytest.mark.parametrize(
    "model, chip",
    [
        ("TU104 [GeForce RTX 2080]", "TU104"),
        ("GA102 [GeForce RTX 3090]", "GA102"),
        ("AD102 [GeForce RTX 4090]", "AD102"),
        ("GB202 [GeForce RTX 5090]", "GB202"),
        ("GP104 [GeForce GTX 1080]", "GP104"),
        ("gm204 [GeForce GTX 980]", "GM204"),
        ("TU117M [GeForce GTX 1650 Mobile / Max-Q]", "TU117"),
        ("GP107M [GeForce GTX 1050 Mobile]", "GP107"),
        ("[GeForce]", ""),
    ],
)
def test_detect_gpus_nvidia_chip(fake_run, model, chip):
    """
    Test that the NVIDIA chip code is extracted and upper-cased, or left empty when absent.
    """
    fake_run(stdout=f'01:00.0 "VGA compatible controller [0300]" "NVIDIA Corporation" "{model}"\n')
    assert probe.detect_gpus() == [("nvidia", chip)]


def test_detect_gpus_deduplicates_vendors(fake_run):
    """
    Test that two GPUs from the same vendor are reported once, with the first one's chip.
    """
    fake_run(
        stdout=(
            '01:00.0 "VGA compatible controller [0300]" "NVIDIA Corporation" "TU104"\n'
            '02:00.0 "VGA compatible controller [0300]" "NVIDIA Corporation" "GA102"\n'
        ),
    )
    assert probe.detect_gpus() == [("nvidia", "TU104")]


def test_detect_gpus_no_gpu(fake_run):
    """
    Test that an empty lspci output means no GPU.
    """
    fake_run(stdout="")
    assert probe.detect_gpus() == []


@pytest.mark.parametrize(
    "family, expected",
    [(family, True) for family in ["GV", "GP", "GM", "GK", "GF", "GT"]]
    + [(family, False) for family in ["TU", "GA", "AD", "GB", "", "TU104"]],
)
def test_is_legacy_nvidia_gpu(family, expected):
    """
    Test that every family from Volta back to Tesla is legacy, and Turing and newer, an empty chip and a full chip
    code are not.
    """
    assert probe.is_legacy_nvidia_gpu(family) is expected


# ----------------------
# Tests - subprocess calls
# ----------------------


_PROBES_OF_ONE_COMMAND = [
    (probe.disk_exists, ("/dev/vda",), "lsblk", "util-linux"),
    (probe.list_disks, (), "lsblk", "util-linux"),
    (probe.disk_usable_space, ("/dev/vda", False, False), "lsblk", "util-linux"),
    (probe.list_crypt_devices, ("/dev/vda",), "lsblk", "util-linux"),
    (probe.keymap_exists, ("us",), "localectl", "systemd"),
    (probe.wifi_interface, (), "iw", "iw"),
    (probe.detect_gpus, (), "lspci", "pciutils"),
]
"""Probes that run a single command and can't tell anything when it's missing or fails, with that command."""


@pytest.mark.parametrize("function, args, command, package", _PROBES_OF_ONE_COMMAND)
def test_probe_tool_missing(fake_run, function, args, command, package):
    """
    Test that a probe whose command isn't installed raises with the package to install, instead of reporting that
    it found nothing.
    """
    fake_run(exc=FileNotFoundError(command))

    with pytest.raises(ProbeToolMissing) as exc_info:
        function(*args)
    assert exc_info.value.command[0] == command
    assert exc_info.value.package == package


@pytest.mark.parametrize("function, args, command, package", _PROBES_OF_ONE_COMMAND)
def test_probe_tool_failing(fake_run, function, args, command, package):
    """
    Test that a probe whose command fails raises with its exit code and stderr, instead of reporting that it found
    nothing.
    """
    fake_run(returncode=32, stderr=f"{command}: something went wrong\n")

    with pytest.raises(ProbeFailed) as exc_info:
        function(*args)
    assert not isinstance(exc_info.value, ProbeToolMissing)
    assert exc_info.value.command[0] == command
    assert exc_info.value.returncode == 32
    assert exc_info.value.stderr == f"{command}: something went wrong\n"
