"""
Live-system probing functions used for semantic config validation and to prefill `keystone init`.
"""

# TODO: Improve the way of getting the disk available size since `lsblk` doesn't care about used/free space
# TODO: Add probe functions to ensure user has enough RAM for installation

import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .exceptions import PackageDatabasesMissing, ProbeFailed, ProbeToolMissing, VolumeGroupsUnreadable

# ----------------------
# Constants
# ----------------------

_PACKAGE_OF_COMMAND = {
    "lsblk": "util-linux",
    "pvs": "lvm2",
    "localectl": "systemd",
    "iw": "iw",
    "pacman": "pacman",
    "lspci": "pciutils",
    "bsdtar": "libarchive",
    "blkid": "util-linux",
}
"""The Arch package that provides each command the probes run, to name it when the command is missing."""

_ARCHISO_ROOT = Path("/run/archiso/airootfs")
_EFI_CHECK_FILE = Path("/sys/firmware/efi/fw_platform_size")
DISK_SENTINEL = Path("/run/keystone/disk_done")
"""Written by the `setup_disks` role once the destructive phase completes. Lives in /run: one ISO session only."""
KEYSTONE_PACKAGE = Path("/tmp/keystone.pkg.tar.zst")
"""The package `bootstrap.sh` builds on the ISO (its `PACKAGE_FILE`), which `install` installs on the target."""
_PKGINFO_VERSION = re.compile(r"^pkgver = (?:\d+:)?(.+)-[^-]+$", re.MULTILINE)
"""The version in a package's `.PKGINFO`: `pkgver = [epoch:]version-pkgrel`, capturing the version alone."""

_FIRST_PARTITION_START_RESERVED = 1 * (1024**2)  # 1 MiB - the first start partition offset
_GPT_END_BYTES_RESERVED = 1 * (1024**2)  # 1 MiB - saved at the end of disk for GPT backup
_LVM_PE_RESERVED = 4 * (1024**2)  # 4 MiB - 1 Physical Extend reserved for LVM metadata
_LUKS2_CONTAINER_RESERVED = 16 * (1024**2)  # 16 MiB - LUKS container size
_RESERVED_BYTES = _FIRST_PARTITION_START_RESERVED + _GPT_END_BYTES_RESERVED
STABLE_DISK_LINK_DIRS = (Path("/dev/disk/by-id"), Path("/dev/disk/by-path"))
"""Where udev links whole disks under names that don't change between boots, in order of preference: by-id (model and
serial), then by-path (the port), for disks without a serial. The other `/dev/disk` directories either change on every
boot (`by-diskseq`) or name filesystems and partitions, which the install wipes (`by-uuid`, `by-partuuid`...)."""
_MACHINE_ID_LINKS = ("wwn-", "nvme-eui.", "nvme-nvme.", "nvme-uuid.")
"""By-id links named after a world-wide identifier rather than the model and serial: valid, but unreadable."""
_BLKID_NOTHING_FOUND = 2
"""`blkid`'s exit code when the device has none of the requested tags or doesn't exist, but also when it can't read
the device (e.g. not root): only the error on stderr tells them apart."""
_ISO_BOOT_MOUNT = "/run/archiso/bootmnt"
"""Where the live ISO mounts the medium it booted from: that disk is never a target."""
_NON_TARGET_DISK_PREFIXES = ("zram", "fd")
"""Names of devices lsblk lists as disks that are never a target: zram swap and floppy drives."""

_ZONEINFO_ROOT = Path("/usr/share/zoneinfo")
_LOCALTIME = Path("/etc/localtime")
_VCONSOLE_CONF = Path("/etc/vconsole.conf")
_LOCALE_GEN = Path("/etc/locale.gen")

_PACMAN_SYNC_DIR = Path("/var/lib/pacman/sync")
_PACMAN_TARGET_NOT_FOUND = re.compile(r"^error: target not found: (\S+)$", re.MULTILINE)

_SIGNATURE_TO_VENDOR = [
    ("nvidia", "nvidia"),
    ("advanced micro", "amd"),
    ("intel", "intel"),
    ("red hat", "qemu"),
    ("virtio", "qemu"),
    ("innotek", "virtualbox"),
    ("vmware", "vmware"),
]
"""Tuple association between `lspci` output signature with GPU vendor."""
_DISPLAY_CLASS = re.compile(r"\[03[0-9a-f]{2}\]$")
"""PCI class 03 (display controller) as printed by `lspci -nn`: VGA (0300), 3D (0302, e.g. Optimus), other (0380)."""
_NVIDIA_LEGACY_FAMILIES = frozenset({"GV", "GP", "GM", "GK", "GF", "GT"})
"""List of Nvidia chips considered legacy (Volta through Tesla)."""


# ----------------------
# Commands
# ----------------------


def _run(*cmd: str, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """
    Run a command with its output captured as text.

    Args:
        *cmd: The command line, e.g. `"lsblk", "--json"`. Its first item must be in `_PACKAGE_OF_COMMAND`.
        check: Raise if the command exits non-zero. Pass False to read the exit code yourself.
        env: The command's environment, instead of keystone's.

    Returns:
        The finished command, with its exit code, stdout and stderr.

    Raises:
        ProbeToolMissing: If the command isn't installed.
        ProbeFailed: If `check` is True and the command exits non-zero.
    """
    command = list(cmd)
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, env=env)
    except FileNotFoundError as e:
        raise ProbeToolMissing(command, _PACKAGE_OF_COMMAND[command[0]]) from e

    if check and result.returncode != 0:
        raise ProbeFailed(command, result.returncode, result.stderr)
    return result


# ----------------------
# ISO and boot
# ----------------------


def is_archiso() -> bool:
    """
    Check whether script is running in the official Arch Linux live ISO or not.
    """
    return _ARCHISO_ROOT.exists()


def disk_setup_done() -> bool:
    """
    Check whether a run already set the disk up in this ISO session, so a re-run keeps that setup unless forced.
    """
    return DISK_SENTINEL.exists()


def is_boot_efi() -> bool:
    """
    Check whether the system boot in UEFI mode or not.
    """
    return _EFI_CHECK_FILE.exists()


# ----------------------
# Environment
# ----------------------


def env_var(name: str) -> str | None:
    """
    Read an environment variable, treating an empty value as unset.

    The single place keystone reads the environment, so tests mock it like any other live-system state. Values are
    often secrets (LUKS, Wi-Fi): callers must never log or print them.

    Args:
        name: Name of the environment variable.

    Returns:
        The value, or None if the variable is unset or empty.
    """
    return os.environ.get(name) or None


# ----------------------
# Disks and LVM
# ----------------------


@dataclass(frozen=True)
class Disk:
    """A whole disk keystone could install to."""

    path: str
    size: int
    """Size in bytes."""
    model: str | None


def disk_kernel_path(device: str) -> str:
    """
    Resolve a disk's link to the kernel's name for it, the one `lsblk` and `pvs` report, so the two can be compared.

    Args:
        device: Path of the disk, e.g. `/dev/disk/by-id/ata-ST1000DM010-2EP102_W9AKN1YJ`.

    Returns:
        The kernel's path, e.g. `/dev/sda`; the device itself when it isn't a link, or doesn't exist.
    """
    return str(Path(device).resolve())


def disk_exists(device: str) -> bool:
    """
    Check whether a block device exists on this machine.

    Args:
        device (str): Device path, e.g. "/dev/nvme0n1", or a link to it (`/dev/disk/by-id/…`).

    Returns:
        bool: True if lsblk reports the device, False otherwise.

    Raises:
        ProbeFailed: If lsblk is missing or fails, so it can't tell.
    """
    result = _run("lsblk", "-J", "-o", "NAME,PATH")
    data = json.loads(result.stdout)
    paths = {dev.get("path") for dev in data.get("blockdevices", [])}
    return disk_kernel_path(device) in paths


def list_disks() -> list[Disk]:
    """
    List the disks keystone could install to, in `lsblk` order.

    Leaves out what is never a target: partitions, loop and optical devices, zram, floppy drives (lsblk reports them
    as disks, e.g. QEMU's `fd0`), disks without media (size 0, e.g. an empty card reader) and the medium the live ISO
    booted from.

    Returns:
        list[Disk]: The candidate disks; empty when there are none.

    Raises:
        ProbeFailed: If lsblk is missing or fails, so it can't tell.
    """
    result = _run("lsblk", "--json", "--list", "--bytes", "--output", "NAME,PKNAME,PATH,SIZE,MODEL,TYPE,MOUNTPOINTS")

    devices = json.loads(result.stdout).get("blockdevices", [])
    iso_media = {dev["pkname"] or dev["name"] for dev in devices if _ISO_BOOT_MOUNT in (dev.get("mountpoints") or [])}
    return [
        Disk(path=dev["path"], size=dev["size"], model=dev.get("model"))
        for dev in devices
        if dev["type"] == "disk"
        and dev["size"]
        and not dev["name"].startswith(_NON_TARGET_DISK_PREFIXES)
        and dev["name"] not in iso_media
    ]


def disk_usable_space(device: str, is_encrypted: bool, is_lvm: bool) -> int:
    """
    Space safely available for user partitions, accounting for all reserves:
    1 MiB start offset, GPT end, LVM PE overhead, LUKS metadata.
    Used by contract to validate that the user's requested sizes fit.

    Args:
        device (str): Device path, e.g. "/dev/nvme0n1", or a link to it (`/dev/disk/by-id/…`).
        is_encrypted (bool): Whether the disk will be encrypted or not.
        is_lvm (bool): Whether the partition layout is `lvm` or not.

    Returns:
        int: Device usable space in bytes; 0 if lsblk doesn't list the device or gives it no size.

    Raises:
        ProbeFailed: If lsblk is missing or fails, so it can't tell.
    """
    lvm_reserved = _LVM_PE_RESERVED if is_lvm else 0
    luks_reserved = _LUKS2_CONTAINER_RESERVED if is_encrypted and is_lvm else 0
    reserved_total = luks_reserved + _RESERVED_BYTES + lvm_reserved

    resolved_device = disk_kernel_path(device)
    result = _run("lsblk", "-J", "-b", "-o", "PATH,SIZE")
    data = json.loads(result.stdout)

    for dev in data.get("blockdevices", []):
        if dev.get("path") == resolved_device and dev.get("size") is not None:
            size = int(dev["size"])
            return size - reserved_total

    return 0


def _devices_of_type(device: str, kind: str, inverse: bool = False) -> list[str]:
    """
    List the block devices of one type in the tree of a device, as `lsblk` walks it.

    Args:
        device: Path of the block device to start from.
        kind: The `lsblk` TYPE to keep, e.g. `disk` or `crypt`.
        inverse: Walk down to what the device lives on, instead of up to what lives on it.

    Returns:
        list[str]: Paths of the matching devices, in `lsblk` order, the device itself included if it matches.

    Raises:
        ProbeFailed: If lsblk is missing or fails, e.g. when the device doesn't exist.
    """
    direction = ["--inverse"] if inverse else []
    result = _run("lsblk", *direction, "--list", "--noheadings", "--paths", "--output", "PATH,TYPE", device)
    return [path for path, type_ in (line.split() for line in result.stdout.splitlines()) if type_ == kind]


def _disks_under(device: str) -> set[str]:
    """
    Trace a block device back to the disks it lives on, through partitions, LUKS mappings or RAID arrays.

    Args:
        device: Path of the block device, e.g. `/dev/sda2` or `/dev/mapper/crypt_lvm_pv`.

    Returns:
        set[str]: Paths of the disks underneath, e.g. {"/dev/sda"}; several for a RAID array.

    Raises:
        ProbeFailed: If lsblk is missing or fails, which it doesn't for a device `pvs` has just listed.
    """
    return set(_devices_of_type(device, "disk", inverse=True))


def list_volume_groups() -> dict[str, set[str]]:
    """
    List the LVM volume groups of this machine and the disks their physical volumes live on.

    Physical volumes that belong to no volume group are left out.

    Returns:
        dict[str, set[str]]: The disks of each volume group, e.g. {"vg0": {"/dev/sda"}}; empty when LVM isn't
            installed.

    Raises:
        VolumeGroupsUnreadable: If `pvs` fails, e.g. when keystone doesn't run as root: skipping the check would let
            an install destroy another disk's volume group.
        ProbeFailed: If lsblk is missing or fails while tracing a physical volume to its disk.
    """
    try:
        result = _run("pvs", "--noheadings", "--separator", ";", "--options", "pv_name,vg_name")
    except ProbeToolMissing:
        return {}
    except ProbeFailed as e:
        raise VolumeGroupsUnreadable(e.command, e.returncode, e.stderr) from e

    volume_groups: dict[str, set[str]] = {}
    for line in result.stdout.splitlines():
        pv, vg = line.strip().split(";")
        if vg:
            volume_groups.setdefault(vg, set()).update(_disks_under(pv))

    return volume_groups


def list_crypt_devices(disk: str) -> list[str]:
    """
    List the open LUKS containers on a disk, at any depth: on a partition, or on a logical volume of a volume group.

    Args:
        disk: Path of the disk, e.g. `/dev/sda`.

    Returns:
        list[str]: Paths of their mappings, e.g. ["/dev/mapper/cryptroot"]; `luks_device` accepts them as `name`.

    Raises:
        ProbeFailed: If lsblk is missing or fails, which it doesn't for a disk validation has checked.
    """
    return _devices_of_type(disk, "crypt")


def disk_ptuuid(device: str) -> str | None:
    """
    Read the partition table identifier of a disk: the GPT disk GUID, or the MBR disk signature of an `msdos` label.

    Reads the disk itself (`blkid -p`), not the udev database, which can lag right after partitioning.

    Args:
        device: Path of the disk, e.g. `/dev/sda` or one of its `/dev/disk/by-id` links.

    Returns:
        The identifier, e.g. `5f3c9a1e-7b2d-4e8f-9c61-0a4d2b7e1f33`, or `c6c05edf` for `msdos`; None when the disk has
            no partition table, or doesn't exist (`blkid` can't tell them apart; validation checks that it exists).

    Raises:
        ProbeFailed: If blkid is missing, or can't read the disk (e.g. keystone doesn't run as root).
    """
    command = ("blkid", "--probe", "--match-tag", "PTUUID", "--output", "value", device)
    result = _run(*command, check=False)
    if result.returncode == _BLKID_NOTHING_FOUND and not result.stderr:
        return None
    if result.returncode != 0:
        raise ProbeFailed(list(command), result.returncode, result.stderr)
    return result.stdout.strip() or None


def _links_to(device: str, directory: Path) -> list[Path]:
    """
    List the links in a `/dev/disk` directory that point to a device, readable names first.

    Args:
        device: The kernel's path of the device, e.g. `/dev/sda`.
        directory: E.g. `/dev/disk/by-id`.

    Returns:
        The links, the ones named after a world-wide identifier last, then the shortest first: a by-id disk has
            several (`ata-<model>_<serial>` and `wwn-…`; `nvme-<model>_<serial>`, with `_1` and `nvme-eui.…`).
            Empty when none points to it, or the directory doesn't exist.
    """
    if not directory.is_dir():
        return []
    links = [link for link in directory.iterdir() if disk_kernel_path(str(link)) == device]
    return sorted(links, key=lambda link: (link.name.startswith(_MACHINE_ID_LINKS), len(link.name), link.name))


def disk_stable_path(device: str) -> str | None:
    """
    Find a path of a disk that doesn't change between boots, unlike `/dev/sdX`: the one to write in the config.

    Prefers `/dev/disk/by-id`, named after the disk's model and serial, and falls back to `/dev/disk/by-path`, named
    after the port it is connected to, for disks without a serial (e.g. a virtio disk).

    Args:
        device: Path of the disk, e.g. `/dev/sda`, or already a link to it.

    Returns:
        The path, e.g. `/dev/disk/by-id/ata-ST1000DM010-2EP102_W9AKN1YJ`; None when udev made no link to the disk.
    """
    kernel_path = disk_kernel_path(device)
    for directory in STABLE_DISK_LINK_DIRS:
        if links := _links_to(kernel_path, directory):
            return str(links[0])
    return None


# ----------------------
# Locale, timezone and keymap
# ----------------------


def locale_exists(locale: str) -> bool:
    """
    Check whether a locale is listed in /etc/locale.gen.

    Args:
        locale (str): Locale identifier, e.g. "en_US.UTF-8".

    Returns:
        bool: True if an entry of /etc/locale.gen (commented or not) names exactly this locale, False otherwise.
    """
    if not _LOCALE_GEN.exists():
        return False
    entry = re.compile(rf"^#?{re.escape(locale)}\s+\S+\s*$", re.MULTILINE)  # e.g. "#en_US.UTF-8 UTF-8"
    return entry.search(_LOCALE_GEN.read_text()) is not None


def timezone_exists(time_region: str) -> bool:
    """
    Check whether a Region/City timezone exists under /usr/share/zoneinfo.

    Args:
        time_region (str): Timezone identifier, e.g. "Europe/Madrid".

    Returns:
        bool: True if the corresponding zoneinfo file exists, False otherwise.
    """
    return (_ZONEINFO_ROOT / time_region).is_file()


def current_timezone() -> str | None:
    """
    Return the timezone this machine is set to, from the `/etc/localtime` symlink.

    Returns:
        str | None: The Region/City identifier, e.g. "Europe/Madrid", or None when `/etc/localtime` is not a symlink
        into `/usr/share/zoneinfo`.
    """
    try:
        target = _LOCALTIME.readlink()
    except OSError:
        return None

    # The symlink may be relative (`../usr/share/zoneinfo/...`): resolve it against /etc without following further
    zone = Path(os.path.normpath(_LOCALTIME.parent / target))
    return str(zone.relative_to(_ZONEINFO_ROOT)) if zone.is_relative_to(_ZONEINFO_ROOT) else None


def current_keymap() -> str | None:
    """
    Return the console keymap this machine is set to, from `/etc/vconsole.conf`.

    On the live ISO a keymap loaded with `loadkeys` leaves no trace there, so it can't be detected.

    Returns:
        str | None: The `KEYMAP` value, e.g. "es", or None when the file or the key is missing.
    """
    try:
        lines = _VCONSOLE_CONF.read_text().splitlines()
    except OSError:
        return None

    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "KEYMAP" and (keymap := value.strip().strip("\"'")):
            return keymap
    return None


def keymap_exists(keymap: str) -> bool:
    """
    Check whether a keymap is available via localectl.

    Args:
        keymap (str): Keymap identifier, e.g. "us".

    Returns:
        bool: True if localectl lists the keymap, False otherwise.

    Raises:
        ProbeFailed: If localectl is missing or fails, so it can't tell.
    """
    result = _run("localectl", "list-keymaps")
    return keymap in result.stdout.splitlines()


# ----------------------
# Network
# ----------------------


def wifi_interface() -> str | None:
    """Detect the first available wireless interface on the system.

    Without wireless hardware, `iw dev` succeeds and lists nothing; it loads `cfg80211` itself when needed.

    Returns:
        The interface name (e.g. 'wlp3s0') or None if no wireless interface is found.

    Raises:
        ProbeFailed: If iw is missing or fails, so it can't tell.
    """
    result = _run("iw", "dev")

    match = re.search(r"Interface (\w+)", result.stdout)
    return match.group(1) if match else None


# ----------------------
# Packages
# ----------------------


def package_version(path: Path) -> str | None:
    """
    Return the version of an Arch package file, as its `.PKGINFO` records it, without its epoch and release.

    Args:
        path: The `.pkg.tar.zst` file.

    Returns:
        The package's version (the PKGBUILD's `pkgver`), or None if there is no file at `path`.

    Raises:
        ProbeToolMissing: If bsdtar isn't installed.
        ProbeFailed: If bsdtar can't read the package, or its `.PKGINFO` has no version.
    """
    if not path.is_file():
        return None

    # bsdtar reads zstd itself, with no zstd binary; it is a dependency of pacman
    command = ["bsdtar", "-xOf", str(path), ".PKGINFO"]
    result = _run(*command)
    match = _PKGINFO_VERSION.search(result.stdout)
    if match is None:
        raise ProbeFailed(command, result.returncode, f"no pkgver in .PKGINFO:\n{result.stdout}")
    return match.group(1)


def _sync_dbs_present() -> bool:
    """
    Check whether pacman's sync databases have been downloaded (`pacman -Sy`).

    Without them, pacman reports every package as "target not found". The Arch ISO ships without them.
    """
    return any(_PACMAN_SYNC_DIR.glob("*.db"))


def packages_not_found(names: list[str]) -> list[str]:
    """
    Return the names pacman can't resolve in the sync databases.

    Uses `pacman -Sp`, which resolves exactly what `pacman -S` would accept (packages, groups and providers)
    without installing anything and without root.

    Args:
        names: Package, group or provider names.

    Returns:
        The names pacman reports as "target not found", in pacman's order. Empty if all resolve.

    Raises:
        ProbeToolMissing: If pacman isn't installed.
        PackageDatabasesMissing: If some names don't resolve and the sync databases are missing, so that tells
            nothing.
        ProbeFailed: If pacman fails for another reason than names it can't resolve.
    """
    if not names:
        return []

    command = ["pacman", "-Sp", "--print-format", "%n", "--", *names]
    result = _run(*command, check=False, env={**os.environ, "LC_ALL": "C"})  # Stable English messages to parse
    if result.returncode == 0:
        return []

    # Without the databases every name is "not found": checked only now, so a missing pacman is reported as such
    if not _sync_dbs_present():
        raise PackageDatabasesMissing(command, result.returncode, result.stderr)

    missing = _PACMAN_TARGET_NOT_FOUND.findall(result.stderr)
    if not missing:
        raise ProbeFailed(command, result.returncode, result.stderr)
    return missing


# ----------------------
# GPUs
# ----------------------


def _extract_nvidia_chip(line: str) -> str:
    """Extract the chip from lspci output e.g. 'TU104', 'GM204', or 'TU117' from the mobile 'TU117M'."""
    chips_pattern = r"\b(G[A-Z]\d+|T[A-Z]\d+|AD\d+|GB\d+)M?\b"
    match = re.search(chips_pattern, line, re.IGNORECASE)
    chip = match.group(1).upper() if match else ""  # Extract the two first chip letters ('AD', 'GV, etc.)
    return chip


def detect_gpus() -> list[tuple[str, str]]:
    """
    Detect GPU vendor(s) and chip codes present in the system via PCI bus.

    Returns:
        A list of (vendor, chip_code) tuples e.g. [('nvidia', 'TU104'), ('amd', '')].
        Empty list if no GPU detected.

    Raises:
        ProbeFailed: If lspci is missing or fails, so it can't tell.
    """
    result = _run("lspci", "-mm", "-nn")

    vendors: list[tuple[str, str]] = []
    seen: set[str] = set()

    for line in result.stdout.splitlines():
        fields = shlex.split(line)  # slot, class, vendor, device, then revision and subsystem
        if len(fields) < 4 or not _DISPLAY_CLASS.search(fields[1]):
            continue
        for signature, vendor in _SIGNATURE_TO_VENDOR:
            if signature in line.lower() and vendor not in seen:
                chip = _extract_nvidia_chip(fields[3]) if vendor == "nvidia" else ""
                vendors.append((vendor, chip))
                seen.add(vendor)

    return vendors


def is_legacy_nvidia_gpu(chip: str) -> bool:
    """
    Check if the Nvidia Chip is considered legacy (Volta, Pascal, Maxwell, etc.)

    Args:
        chip (str): Code of the chip (GV, GP, etc.)

    Returns:
        bool: True if chip is legacy, False otherwise.
    """
    return chip in _NVIDIA_LEGACY_FAMILIES
