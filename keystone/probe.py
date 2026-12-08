"""
Live-system probing functions used for semantic config validation.
"""

# TODO: Improve the way of getting the disk available size since `lsblk` doesn't care about used/free space
# TODO: Add probe functions to ensure user has enough RAM for installation
# TODO: Improve the general usage of `subprocess.run` and the handling of exceptions

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

_FIRST_PARTITION_START_RESERVED = 1 * (1024**2)  # 1 MiB - the first start partition offset
_GPT_END_BYTES_RESERVED = 1 * (1024**2)  # 1 MiB - saved at the end of disk for GPT backup
_LVM_PE_RESERVED = 4 * (1024**2)  # 4 MiB - 1 Physical Extend reserved for LVM metadata
_LUKS2_CONTAINER_RESERVED = 16 * (1024**2)  # 16 MiB - LUKS container size
_RESERVED_BYTES = _FIRST_PARTITION_START_RESERVED + _GPT_END_BYTES_RESERVED

_ZONEINFO_ROOT = Path("/usr/share/zoneinfo")
_LOCALE_GEN = Path("/etc/locale.gen")
_EFI_CHECK_FILE = Path("/sys/firmware/efi/fw_platform_size")
_ARCHISO_ROOT = Path("/run/archiso/airootfs")
_PACMAN_SYNC_DIR = Path("/var/lib/pacman/sync")

DISK_SENTINEL = Path("/run/keystone/disk_done")
"""Written by the `setup_disks` role once the destructive phase completes. Lives in /run: one ISO session only."""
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
"""Tuple association between `lscpi` output signature with GPU vendor."""
_DISPLAY_CLASS = re.compile(r"\[03[0-9a-f]{2}\]$")
"""PCI class 03 (display controller) as printed by `lspci -nn`: VGA (0300), 3D (0302, e.g. Optimus), other (0380)."""

_NVIDIA_LEGACY_FAMILIES = frozenset({"GV", "GP", "GM", "GK", "GF", "GT"})
"""List of Nvidia chips considered legacy (Volta through Tesla)."""


def is_archiso() -> bool:
    """
    Check whether script is running in the official Arch Linux live ISO or not.
    """
    return _ARCHISO_ROOT.exists()


def disk_setup_done() -> bool:
    """
    Check whether the disks were already set up in this ISO session, so a re-run won't wipe them.
    """
    return DISK_SENTINEL.exists()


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


def is_boot_efi() -> bool:
    """
    Check whether the system boot in UEFI mode or not.
    """
    return _EFI_CHECK_FILE.exists()


def disk_exists(device: str) -> bool:
    """
    Check whether a block device exists on this machine.

    Args:
        device (str): Device path, e.g. "/dev/nvme0n1".

    Returns:
        bool: True if lsblk reports the device, False otherwise.
    """
    try:
        result = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,PATH"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False

    data = json.loads(result.stdout)
    paths = {dev.get("path") for dev in data.get("blockdevices", [])}
    return device in paths


def disk_usable_space(device: str, is_encrypted: bool, is_lvm: bool) -> int:
    """
    Space safely available for user partitions, accounting for all reserves:
    1 MiB start offset, GPT end, LVM PE overhead, LUKS metadata.
    Used by contract to validate that the user's requested sizes fit.

    Args:
        device (str): Device path, e.g. "/dev/nvme0n1".
        is_encrypted (bool): Whether the disk will be encrypted or not.
        is_lvm (bool): Whether the partition layout is `lvm` or not.

    Returns:
        int: Device usable space in bytes.
    """
    lvm_reserved = _LVM_PE_RESERVED if is_lvm else 0
    luks_reserved = _LUKS2_CONTAINER_RESERVED if is_encrypted and is_lvm else 0
    reserved_total = luks_reserved + _RESERVED_BYTES + lvm_reserved

    try:
        result = subprocess.run(
            ["lsblk", "-J", "-b", "-o", "PATH,SIZE"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return 0

    data = json.loads(result.stdout)

    for dev in data.get("blockdevices", []):
        if dev.get("path") == device and dev.get("size") is not None:
            size = int(dev["size"])
            return size - reserved_total

    return 0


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


def keymap_exists(keymap: str) -> bool:
    """
    Check whether a keymap is available via localectl.

    Args:
        keymap (str): Keymap identifier, e.g. "us".

    Returns:
        bool: True if localectl lists the keymap, False otherwise (including if localectl itself is unavailable).
    """
    try:
        result = subprocess.run(
            ["localectl", "list-keymaps"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False

    return keymap in result.stdout.splitlines()


def wifi_interface() -> str | None:
    """Detect the first available wireless interface on the system.

    Returns:
        The interface name (e.g. 'wlp3s0') or None if no wireless interface is found.
    """
    try:
        result = subprocess.run(["iw", "dev"], capture_output=True, text=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None

    match = re.search(r"Interface (\w+)", result.stdout)
    return match.group(1) if match else None


def pacman_sync_dbs_present() -> bool:
    """
    Check whether pacman's sync databases have been downloaded (`pacman -Sy`).

    Without them, pacman reports every package as "target not found". The Arch ISO ships without them.
    """
    return any(_PACMAN_SYNC_DIR.glob("*.db"))


def packages_not_found(names: list[str]) -> list[str]:
    """
    Return the names pacman can't resolve in the sync databases.

    Uses `pacman -Sp`, which resolves exactly what `pacman -S` would accept (packages, groups and providers)
    without installing anything and without root. Requires the sync databases (see `pacman_sync_dbs_present`).

    Args:
        names: Package, group or provider names.

    Returns:
        The names pacman reports as "target not found", in pacman's order. Empty if all resolve.

    Raises:
        RuntimeError: If pacman is not installed or fails for another reason.
    """
    if not names:
        return []

    try:
        result = subprocess.run(
            ["pacman", "-Sp", "--print-format", "%n", "--", *names],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "LC_ALL": "C"},  # Stable English messages to parse
        )
    except FileNotFoundError as e:
        raise RuntimeError("pacman is not installed") from e

    if result.returncode == 0:
        return []

    missing = _PACMAN_TARGET_NOT_FOUND.findall(result.stderr)
    if not missing:
        raise RuntimeError(f"pacman -Sp failed: {result.stderr.strip()}")
    return missing


def detect_gpus() -> list[tuple[str, str]]:
    """
    Detect GPU vendor(s) and chip codes present in the system via PCI bus.

    Returns:
        A list of (vendor, chip_code) tuples e.g. [('nvidia', 'TU104'), ('amd', '')].
        Empty list if no GPU detected.
    """
    try:
        result = subprocess.run(["lspci", "-mm", "-nn"], capture_output=True, text=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []

    def _extract_nvidia_chip(line: str) -> str:
        """Extract the chip from lspci output e.g. 'TU104', 'GM204', or 'TU117' from the mobile 'TU117M'."""
        chips_pattern = r"\b(G[A-Z]\d+|T[A-Z]\d+|AD\d+|GB\d+)M?\b"
        match = re.search(chips_pattern, line, re.IGNORECASE)
        chip = match.group(1).upper() if match else ""  # Extract the two first chip letters ('AD', 'GV, etc.)
        return chip

    vendors = []
    seen = set()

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


def git_uncommitted_paths(repo: Path, pathspecs: list[str]) -> list[str]:
    """
    Return the files under `pathspecs` that differ from the last commit of the git repository at `repo`.

    Counts modified, staged, deleted, untracked and ignored files: anything that would be read from the working
    tree but is not in the commit. A repository without commits reports every file.

    Args:
        repo: Root of the git working tree.
        pathspecs: Paths to check, relative to `repo`.

    Returns:
        The paths as `git status --porcelain` prints them, relative to `repo`. Empty if everything is committed.

    Raises:
        RuntimeError: If `repo` is not the root of a git repository, git is not installed, or git fails (e.g. a
            repository owned by another user, see `safe.directory`).
    """
    # A `.git` directory (or file, in worktrees and submodules) only exists at the root of a working tree
    if not (repo / ".git").exists():
        raise RuntimeError(f"'{repo}' is not the root of a git repository")

    try:
        result = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "--ignored", "--untracked-files=all", "--", *pathspecs],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as e:
        raise RuntimeError("git is not installed") from e

    if result.returncode != 0:
        raise RuntimeError(f"git status failed: {result.stderr.strip()}")

    # Porcelain v1 lines are "XY <path>": a two-letter status, a space and the path
    return [line[3:] for line in result.stdout.splitlines()]
