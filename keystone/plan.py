"""
Parsing of the user input into serialized data that Ansible can understand.

This module exposes `Plan` object that will be consumed by Ansible through `runner` module.
"""

import re
from hashlib import pbkdf2_hmac
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from .contract import (
    MACHINE_FILE,
    REST_OF_DISK_KEYWORD,
    DesktopEnvEnum,
    DriversModeEnum,
    InstallSpec,
    MachineConfig,
    SSHPermitRootLoginEnum,
    SystemSpec,
    convert_size_to_bytes,
)
from .probe import (
    DISK_SENTINEL,
    KEYSTONE_PACKAGE,
    detect_gpus,
    disk_kernel_path,
    disk_usable_space,
    env_var,
    is_boot_efi,
    list_crypt_devices,
    list_volume_groups,
    wifi_interface,
)
from .state import AuthorizedKey, Managed

# Partition and filesystem related constants
_FIRST_PARTITION_START_MIB = 1
_PARTED_UNIT = "MiB"
SYSTEM_ROOT = Path("/mnt")
"""Where the install mounts the target: the playbook installs under it, and `install` writes the state there."""
_STANDARD_FSTYPE = "ext4"
_BOOT_FSTYPE = "vfat"

# LVM-related constants
_PESIZE_MIB = 4
_LVM_PARTITION_NAME = "lvm_pv"
_LVM_PARTITIONS = ("root", "var", "home", "swap")
"""List of partitions that will live inside of the LVM's VG (if layout is lvm)."""

# Encryption-related constants
_LUKS_CONTAINER_SIZE_MIB = 16
_CRYPT_DEVICE_PREFIX = "crypt_"
"""Prefix used to name the LUKS containers."""

_SECRET_SYSTEM_FIELDS = {"system": {"user": {"password", "root_password"}}}
"""`SystemSpec` fields left out of `ansible_vars`: they reach Ansible through `Plan.secrets` instead."""

_GPU_VENDOR_TO_DRIVERS_MAP = {
    "nvidia": ["nvidia-open"],
    "amd": ["mesa", "vulkan-radeon", "libva-mesa-driver"],
    "intel": ["mesa", "vulkan-intel", "intel-media-driver"],
    "qemu": ["mesa"],
    "virtualbox": ["mesa"],
    "vmware": ["mesa", "open-vm-tools"],
}
"""GPU vendor to drivers package map."""

_BASE_SYSTEM_PACKAGES = ["base", "base-devel", "linux", "linux-firmware", "python", "git", "bash"]
"""Packages pacstrap installs on every target system. `bash` already comes with `base`, but is listed so that the
state's `managed` set never records it: `system.user.shell: bash` would make it a managed package, and switching to
another shell would make `apply` remove it (ADR-0011)."""

_BASE_SYSTEM_PACKAGES_LVM = [*_BASE_SYSTEM_PACKAGES, "lvm2"]
"""Base packages of an LVM layout: `lvm2` provides the LVM tools and the initramfs hook."""

_GRUB_BIOS_PACKAGES = ["grub"]
"""Packages GRUB needs to boot in BIOS mode."""

_GRUB_EFI_PACKAGES = [*_GRUB_BIOS_PACKAGES, "efibootmgr", "os-prober"]
"""Packages GRUB needs to boot in UEFI mode: `efibootmgr` writes the boot entry."""

_DESKTOP_ENV_PACKAGES = {
    "gnome": [
        "gnome",
        "gnome-tweaks",
        "gdm",
        "wayland",
        "xorg-xwayland",
        "pipewire",
        "pipewire-pulse",
        "pipewire-alsa",
        "wireplumber",
    ],
    "kde": [
        "plasma",
        "kde-applications",
        "sddm",
        "wayland",
        "xorg-xwayland",
        "pipewire",
        "pipewire-pulse",
        "pipewire-alsa",
        "wireplumber",
    ],
}
"""Packages to be installed depending on the DE selected by the user."""

_DESKTOP_ENV_SERVICE = {
    "gnome": "gdm",
    "kde": "sddm",
}
"""Services to be enabled depending on the DE selected by the user."""

_SSH_PACKAGE = "openssh"
"""Package `security.ssh` installs."""
_SSH_SERVICE = "sshd"
"""Service `security.ssh` enables."""

_PARU_PACKAGE = "paru-bin"
"""The AUR package `packages.install_paru` builds: the prebuilt binary of a tagged paru release, so there is no Rust
toolchain to install and nothing to compile. Also the name of its AUR repository and of the package file it builds."""
_PARU_DEPENDENCIES = ["git"]
"""Runtime dependencies of paru, which makepkg won't install: it runs without --syncdeps, so a missing one fails the
build."""

_NETWORK_MANAGER_PACKAGE = "networkmanager"
"""Package the `network` role installs on every system, whatever the config says."""
_NETWORK_MANAGER_SERVICE = "NetworkManager"
"""Service the `network` role enables on every system, whatever the config says."""

_ALWAYS_INSTALLED_PACKAGES = frozenset({*_BASE_SYSTEM_PACKAGES_LVM, *_GRUB_EFI_PACKAGES, _NETWORK_MANAGER_PACKAGE})
"""Packages keystone installs on some or every system whatever the config declares, never recorded as managed, so
`apply` never removes one even if the config declares it too (ADR-0011). Every layout's and firmware's packages are
in it, `lvm2` and `efibootmgr` included: a system package is safer kept than removed."""

_WIFI_PROFILE_DIR = Path("/etc/NetworkManager/system-connections")
"""Where NetworkManager reads its connection profiles: the Wi-Fi one is named after its SSID."""

_IWD_PROFILE_DIR = Path("/var/lib/iwd")
"""Where iwd, the live ISO's Wi-Fi daemon, reads its network profiles: one per SSID."""

_IWD_VERBATIM_SSID_PATTERN = re.compile(r"[A-Za-z0-9 _-]+")
"""SSIDs iwd names its profile after as they are; any other is hex-encoded (`man iwd.network`, NAMING)."""


# ----------------------
# Helper functions
# ----------------------


def _bytes_to_mib(b: int) -> int:
    """
    Convert bytes to MiB.
    """
    return b // (1024**2)


def _wifi_profile_path(ssid: str) -> Path:
    """
    Name the NetworkManager profile of a Wi-Fi network after its SSID, escaped for a file name.

    `%` is escaped first, so the name maps back to one SSID only (`a/b` gives `a%2Fb`, `a%2Fb` gives `a%252Fb`); `/` so
    that the profile stays in its directory; a leading dot because NetworkManager ignores hidden files. The name is the
    same on every run, as the state's managed files need (ADR-0011).

    Returns:
        Path: The profile's path on the installed system.
    """
    file_name = ssid.replace("%", "%25").replace("/", "%2F")
    if file_name.startswith("."):
        file_name = file_name.replace(".", "%2E", 1)
    return _WIFI_PROFILE_DIR / f"{file_name}.nmconnection"


def _iwd_profile_path(ssid: str) -> Path:
    """
    Name the iwd profile of a WPA-PSK Wi-Fi network after its SSID, as iwd does: as it is when it holds only ASCII
    letters, digits, spaces, `_` and `-`, else `=` followed by its UTF-8 bytes in lowercase hex. iwd ignores a profile
    named otherwise (`storage_network_ssid_from_path` in iwd's `src/storage.c`).

    Returns:
        Path: The profile's path on the live ISO.
    """
    name = ssid if _IWD_VERBATIM_SSID_PATTERN.fullmatch(ssid) else f"={ssid.encode().hex()}"
    return _IWD_PROFILE_DIR / f"{name}.psk"


def _escape_key_file_value(value: str) -> str:
    r"""
    Escape a string for a NetworkManager profile, a GLib key file.

    GLib reads `\` as an escape and drops a leading space (`\s` keeps it). Those are the only escapes a value from the
    config needs: the contract refuses the control characters GLib would also escape, and anything else, a trailing
    space or `;` included, reads back as written (checked with GLib's parser).

    Returns:
        str: The value as the key file holds it.
    """
    escaped = value.replace("\\", "\\\\")
    if escaped.startswith(" "):
        escaped = escaped.replace(" ", "\\s", 1)
    return escaped


def _derive_wifi_psk(ssid: str, passphrase: str) -> str:
    """Derive WPA2 PSK from SSID and passphrase using PBKDF2-HMAC-SHA1 (IEEE 802.11)."""
    return pbkdf2_hmac("sha1", passphrase.encode(), ssid.encode(), 4096, 32).hex()


def _required_env_var(name: str, feature: str) -> str:
    """
    Read an environment variable the contract already required.

    Raises:
        ValueError: If it is unset, which means contract validation was skipped: a keystone bug.
    """
    value = env_var(name)
    if value is None:
        raise ValueError(f"{feature} is enabled but '{name}' is unset; contract validation should have rejected it")
    return value


def _align_down(x: int, multiple: int) -> int:
    """
    Returns the `x` closest multiple of `multiple` rounding down.
    """
    return (x // multiple) * multiple


def _mount_path(partition_name: str) -> str:
    """
    Returns the filesystem path of a given partition.
    """
    if partition_name == "root":
        return str(SYSTEM_ROOT)

    return str(SYSTEM_ROOT / partition_name)


def _partition_device_name(device: str, number: int) -> str:
    """
    Returns the partition device path for a given disk device and partition number.
    """
    suffix = "p" if device[-1].isdigit() else ""
    return f"{device}{suffix}{number}"


def _lvm_device_name(vg: str, lv: str) -> str:
    """
    Converts VG and LV names into the standard /dev/mapper path, escaping single hyphens with double hyphens.
    """
    vg_escaped = vg.replace("-", "--")
    lv_escaped = lv.replace("-", "--")
    return f"/dev/mapper/{vg_escaped}-{lv_escaped}"


def _encrypted_container_name(partition_name: str) -> str:
    """
    Returns the container name related to a partition.
    """
    return _CRYPT_DEVICE_PREFIX + partition_name


def _encrypted_device_name(partition_name: str) -> str:
    """
    Returns the path to the encrypted device relative to a partition.
    """
    return "/dev/mapper/" + _encrypted_container_name(partition_name)


def _calculate_partition_names(install_spec: InstallSpec) -> list[str]:
    """
    Names of the disk partitions the spec asks for, in disk order: in LVM, the PV replaces the partitions it holds.
    """
    names = list(install_spec.disks.partitions.model_dump(exclude_none=True))
    if install_spec.disks.layout != "lvm":
        return names
    return [name for name in names if name not in _LVM_PARTITIONS] + [_LVM_PARTITION_NAME]


# ----------------------
# Types
# ----------------------


class _MountEntry(TypedDict):
    """
    Dict containing the filesystem path mount point along with the device and filesystem target.
    """

    path: str
    src: str
    fstype: str


class _PartitionEntry(TypedDict):
    """
    Dict containing all the values related to partition and used as the source of truth for subsequent plans
    such as `_MountPlan` or `EncryptionPlan`.
    """

    name: str
    number: int
    device: str
    active_device: str
    mount_path: str
    part_start: int
    part_end: int
    label: str
    flags: NotRequired[list[str]]


class _LogicalVolumeEntry(TypedDict):
    """
    Dict containing values for the Ansible's module `community.general.lvol`.
    """

    lv: str
    size: int


class _EncryptedDeviceEntry(TypedDict):
    """
    Dict containing the values for the Ansible's module `community.crypto.luks_device`.
    """

    device: str
    name: str


_PartitionSizeMap = dict[str, int]
"""Map containing partition name as key and size as value."""

_LogicalVolumePlan = list[_LogicalVolumeEntry]
"""List of LVM Logical Volumes metadata."""

_MountPlan = list[_MountEntry]
"""List of mount entries."""

_PartitionPlan = list[_PartitionEntry]
"""List of partitions that will be created."""

_EncryptionPlan = list[_EncryptedDeviceEntry]
"""List of partitions that will be encrypted."""


# ----------------------
# Main module logic
# ----------------------


class Plan:
    """
    Translates a validated host config (`InstallSpec` + `SystemSpec`) into a dictionary of variables
    that the Ansible runner can consume natively.

    `machine` is what the installed system will follow (ADR-0008). It is passed through as the rendered contents of
    `/etc/keystone/machine.yml`, so the file format lives in one place, next to the model that reads it back.

    `clone_from` is the local repo to clone as the user's working copy (ADR-0009): the clone goes to `machine.repo`,
    at `machine.ref`, so it is always where `machine.yml` points. None for a URL, which gets no working copy.
    """

    def __init__(
        self,
        install_spec: InstallSpec,
        system_spec: SystemSpec,
        machine: MachineConfig,
        clone_from: Path | None = None,
    ) -> None:
        """
        Initialize calculations and build variables for Ansible runner.
        """
        self._install_spec = install_spec
        self._system_spec = system_spec
        self._machine = machine
        self._clone_from = clone_from

        # Base disk-related flags and variables
        self._disk = self._install_spec.disks.disk
        self._disk_kernel_path = disk_kernel_path(self._disk)
        self._is_lvm = self._install_spec.disks.layout == "lvm"
        self._is_encrypt = self._install_spec.disks.encryption.enabled
        self._is_boot_efi = is_boot_efi()
        self._lvm_config = self._install_spec.disks.lvm_config
        self._disk_total_usable_bytes = disk_usable_space(self._disk, self._is_encrypt, self._is_lvm)

        # Key-value maps containing partition name as key and size as value
        self._partition_size_map = self._calculate_partition_size()
        self._partition_size_map_lvm = self._calculate_lvm_partition_size()

        # Partitioning data used as source of truth for downstream plan generators (`_MountPlan`, `_EncryptionPlan`)
        self._partition_plan = self._build_partition_plan()
        self._partition_plan_map = {p["name"]: p for p in self._partition_plan}

        # Decided once, before `ansible_vars`: the playbook gets them and `managed` records them, so the two agree
        self._gpu_driver_packages = self._build_gpu_driver_packages()
        self._root_authorized_key = self._build_root_authorized_key()
        self._wifi_ssid = self._read_wifi_ssid()

        # Main output payload consumed by `runner`
        self.ansible_vars = self._build_plan()

        # What the state records this run applied, built from `ansible_vars`
        self.managed = self._build_managed()

        # Kept apart from `ansible_vars`, which ansible-runner records on the command line and in its artifacts
        self.secrets = self._build_secrets()
        self.secret_env_vars = self._build_secret_env_vars()

    # ----------------------
    # Ansible variables
    # ----------------------

    def _build_plan(self) -> dict[str, Any]:
        """
        Build the variables passed to ansible-runner: the config itself, and what keystone decides from it, grouped by
        the role or play that reads it. Keys stay flat: a role may read another group's key, e.g. `boot` reads
        `swap_device` to resume from it.
        """
        return {
            **self._config_vars(),
            **self._common_vars(),
            **self._live_iso_vars(),
            **self._setup_disks_vars(),
            **self._pacstrap_vars(),
            **self._network_vars(),
            **self._packages_vars(),
            **self._desktop_vars(),
            **self._security_vars(),
            **self._boot_vars(),
            **self._finalize_vars(),
        }

    def _config_vars(self) -> dict[str, Any]:
        """
        Both specs, merged: their top-level sections keep the shape of a single config file. Secrets are left out.
        """
        return {
            **self._install_spec.model_dump(exclude_none=True),
            **self._system_spec.model_dump(exclude_none=True, exclude=_SECRET_SYSTEM_FIELDS),
        }

    def _common_vars(self) -> dict[str, Any]:
        """
        Variables several plays read, including `runner`, which builds the inventory from them.
        """
        return {"system_root": str(SYSTEM_ROOT)}

    def _live_iso_vars(self) -> dict[str, Any]:
        """
        Variables of the play that prepares the live ISO, if Wi-Fi is enabled: the wireless interface to connect with
        and the path of iwd's profile.
        """
        if self._wifi_ssid is None:
            return {}
        return {"wifi_iface": wifi_interface(), "wifi_iwd_profile_path": str(_iwd_profile_path(self._wifi_ssid))}

    def _setup_disks_vars(self) -> dict[str, Any]:
        """
        Variables of the `setup_disks` role: what to wipe, the partitions, their LUKS containers and LVM volumes, swap
        and the mounts.
        """
        disk_vars: dict[str, Any] = {
            "parted_unit": _PARTED_UNIT,
            "disk_sentinel_path": str(DISK_SENTINEL),
            "lvm_enabled": self._is_lvm,
            "partition_plan": self._partition_plan,
            "mount_plan": self._build_mount_plan(),
            "swap_device": self._get_swap_device(),
            # Volume groups on the target disk, which the wipe removes whatever their name. Validation rejects any
            # that also spans another disk, so removing them touches no other disk
            "vgs_to_wipe": sorted(
                vg for vg, devices in list_volume_groups().items() if self._disk_kernel_path in devices
            ),
            # LUKS containers open on the target disk, at any depth. The wipe closes them after removing the volume
            # groups, which may live on one of them
            "crypts_to_close": list_crypt_devices(self._disk),
        }

        if self._is_encrypt:
            disk_vars["encryption_plan"] = self._build_encryption_plan()

        if self._is_lvm:
            disk_vars["lvm_pesize"] = _PESIZE_MIB
            disk_vars["lvm_volumes_plan"] = self._build_lvm_lv_plan()
            disk_vars["lvm_pv_device"] = self._partition_plan_map[_LVM_PARTITION_NAME]["active_device"]

        return disk_vars

    def _pacstrap_vars(self) -> dict[str, Any]:
        """
        Variables of the `pacstrap` role: the base packages, the machine file, and the LUKS containers to open at boot
        from crypttab (none without encryption).
        """
        non_root_encryption_plan: _EncryptionPlan = []
        if self._is_encrypt:
            # The initramfs opens the root container; the others are opened at boot from crypttab, with a keyfile
            root_container = self._build_encrypted_root_device()["container_name"]
            non_root_encryption_plan = [
                entry for entry in self._build_encryption_plan() if entry["name"] != root_container
            ]

        return {
            "base_system_packages": _BASE_SYSTEM_PACKAGES_LVM if self._is_lvm else _BASE_SYSTEM_PACKAGES,
            "machine_file": {"path": str(MACHINE_FILE), "content": self._machine.render()},
            "non_root_encryption_plan": non_root_encryption_plan,
        }

    def _network_vars(self) -> dict[str, Any]:
        """
        Variables of the `network` role: the hosts file, the NetworkManager package and service, and the Wi-Fi
        profile's path, id and SSID when Wi-Fi is enabled.
        """
        network = self._system_spec.network
        domain = network.domain or "localdomain"
        network_vars: dict[str, Any] = {
            "hosts_entry": f"127.0.1.1 {network.hostname} {network.hostname}.{domain}",
            "network_manager_package": _NETWORK_MANAGER_PACKAGE,
            "network_manager_service": _NETWORK_MANAGER_SERVICE,
        }
        if self._wifi_ssid is not None:
            network_vars["wifi_profile_path"] = str(_wifi_profile_path(self._wifi_ssid))
            network_vars["wifi_profile_id"] = _escape_key_file_value(self._wifi_ssid)
            # Bytes, as NetworkManager writes an SSID that isn't ASCII: no escaping to get wrong
            network_vars["wifi_ssid_bytes"] = list(self._wifi_ssid.encode())
        return network_vars

    def _packages_vars(self) -> dict[str, Any]:
        """
        Variables of the `packages` role: the video driver packages, and the paru package with its dependencies.
        """
        return {
            "gpu_drivers_packages": self._gpu_driver_packages,
            "paru_package": _PARU_PACKAGE,
            "paru_dependencies": _PARU_DEPENDENCIES,
        }

    def _desktop_vars(self) -> dict[str, Any]:
        """
        Variables of the `desktop` role: the packages and display manager of the desktop environment, if any.
        """
        selected_de = self._system_spec.desktop.environment
        if selected_de == DesktopEnvEnum.NONE:
            return {}
        return {"de_packages": _DESKTOP_ENV_PACKAGES[selected_de], "dm_service": _DESKTOP_ENV_SERVICE[selected_de]}

    def _security_vars(self) -> dict[str, Any]:
        """
        Variables of the `security` role: the SSH package and service, and root's SSH key, only when SSH is enabled and
        lets root in.
        """
        security_vars: dict[str, Any] = {"ssh_package": _SSH_PACKAGE, "ssh_service": _SSH_SERVICE}
        if self._root_authorized_key is not None:
            security_vars["root_authorized_key"] = self._root_authorized_key
        return security_vars

    def _boot_vars(self) -> dict[str, Any]:
        """
        Variables of the `boot` role: the initramfs hooks, whether to resume from swap, the encrypted root device, and
        the boot mode with the GRUB packages it needs.
        """
        # Resume from hibernation wherever the initramfs can reach swap before mounting root. Not in an encrypted
        # standard layout: crypt_swap is unlocked from a keyfile on root through crypttab, and the busybox initramfs
        # only unlocks root's container (https://github.com/jcorgue/keystone/issues/97)
        enable_resume = self._get_swap_device() is not None and (self._is_lvm or not self._is_encrypt)
        boot_vars: dict[str, Any] = {
            "is_boot_efi": self._is_boot_efi,
            "enable_resume": enable_resume,
            "mkinitcpio_hooks": self._build_mkinitcpio_hooks(enable_resume),
            "grub_packages": _GRUB_EFI_PACKAGES if self._is_boot_efi else _GRUB_BIOS_PACKAGES,
        }

        if self._is_encrypt:
            boot_vars["encryption_root_device"] = self._build_encrypted_root_device()

        return boot_vars

    def _finalize_vars(self) -> dict[str, Any]:
        """
        Variables of the play that finalizes the install: the keystone package bootstrap.sh built, to install on the
        target, and the user's working copy of a local repo, cloned where `machine.yml` points (`--clone-to` or the
        default). No working copy for a URL.
        """
        finalize_vars: dict[str, Any] = {"keystone_package": str(KEYSTONE_PACKAGE)}
        if self._clone_from is not None:
            finalize_vars["working_copy"] = {
                "source": str(self._clone_from),
                "dest": self._machine.repo,
                "version": self._machine.ref,
            }
        return finalize_vars

    # ----------------------
    # setup_disks helpers
    # ----------------------

    def _calculate_partition_size(self) -> _PartitionSizeMap:
        """
        Parses user input sizes (i.e "50 MiB") into exact MiB integers, dinamically resolving "100%FREE".
        Returns a key-value map where key is the partition name and value is the size.
        """
        partition_size_map: _PartitionSizeMap = {}
        allocated_bytes = 0
        dynamic_partition = None

        partitions_raw = self._install_spec.disks.partitions.model_dump(exclude_none=True)

        """
        NOTE: model_dump() preserves the field declaration order from `contract.PartitionsConfig`.
        The partition layout therefore follows the order defined in the Pydantic model.
        """

        # Calculate fixed sizes
        for part_name, size_str in partitions_raw.items():
            if size_str == REST_OF_DISK_KEYWORD:
                dynamic_partition = part_name
                continue

            size_bytes = convert_size_to_bytes(size_str)

            allocated_bytes += size_bytes
            partition_size_map[part_name] = _bytes_to_mib(size_bytes)

        # Allocate remaining space to the 100%FREE partition (if any)
        if dynamic_partition:
            remaining_bytes = self._disk_total_usable_bytes - allocated_bytes
            partition_size_map[dynamic_partition] = _bytes_to_mib(remaining_bytes)

        return partition_size_map

    def _calculate_lvm_partition_size(self) -> _PartitionSizeMap:
        """
        Map each disk partition of the LVM layout to its size in MiB: the partitions of `_LVM_PARTITIONS` become one,
        the LVM physical volume, sized to hold them plus one physical extent and, if encrypted, the LUKS header. Outside
        LVM there is no physical volume, so it returns the standard sizes unchanged.

        Returns:
            The size of each partition, keyed by name, in disk order.
        """
        pv_size = _PESIZE_MIB

        # Ensure that the PV has enough space for LUKS container + VG
        if self._is_encrypt:
            pv_size += _LUKS_CONTAINER_SIZE_MIB

        # Add the sizes of all LVM partitions into one single pv
        pv_size += sum(size for name, size in self._partition_size_map.items() if name in _LVM_PARTITIONS)

        return {
            name: pv_size if name == _LVM_PARTITION_NAME else self._partition_size_map[name]
            for name in _calculate_partition_names(self._install_spec)
        }

    def _get_active_device(self, part_name: str, part_number: int) -> str:
        """
        Returns the final block device path for a given partition.
        Resolves to the LUKS mapper device when encryption is enabled, for every partition except /boot (swap
        included); otherwise returns the raw partition device path.
        """
        raw_device = _partition_device_name(self._disk_kernel_path, part_number)

        if self._is_encrypt and part_name != "boot":
            return _encrypted_device_name(part_name)

        return raw_device

    def _build_partition_plan(self) -> _PartitionPlan:
        """
        Builds a sequential list of dictionaries ready to be consumed by Ansible's `parted` module.
        """
        partition_plan: _PartitionPlan = []
        current_start_mib = _FIRST_PARTITION_START_MIB
        current_part_number = 1
        selected_partitions = self._partition_size_map_lvm if self._is_lvm else self._partition_size_map
        label = "gpt" if self._is_boot_efi else "msdos"  # Parted partition scheme

        for part_name, part_size in selected_partitions.items():
            partition: _PartitionEntry = {
                "number": current_part_number,
                "device": _partition_device_name(self._disk_kernel_path, current_part_number),
                "active_device": self._get_active_device(part_name, current_part_number),
                "mount_path": _mount_path(part_name),
                "part_start": current_start_mib,
                "part_end": current_start_mib + part_size,
                "label": label,
                "name": part_name,
                "flags": [],
            }

            if part_name == "boot":
                partition["flags"] = ["esp"] if self._is_boot_efi else ["boot"]

            elif part_name == _LVM_PARTITION_NAME:
                partition["flags"] = ["lvm"]

            partition_plan.append(partition)
            current_part_number += 1
            current_start_mib += part_size

        return partition_plan

    def _build_encryption_plan(self) -> _EncryptionPlan:
        """
        Build the list of disk partitions that will be encrypted using LUKS: every partition except /boot.
        In an LVM layout, that is the PV, and with it every logical volume, swap included.
        """
        encryption_plan: _EncryptionPlan = [
            {
                "device": p["device"],
                "name": _encrypted_container_name(p["name"]),
            }
            for p in self._partition_plan_map.values()
            if p["name"] != "boot"
        ]

        return encryption_plan

    def _build_mount_plan(self) -> _MountPlan:
        """
        Builds the partition device and destination paths for each mountpoint.

        Dispatches to layout-specific helpers since the two layouts source their
        device information differently.
        """
        mount_plan = self._build_mount_plan_lvm() if self._is_lvm else self._build_mount_plan_standard()

        # Sort by path length so shorter root path (/mnt) are mounted before nested ones (/mnt/boot, /mnt/home)
        mount_plan.sort(key=lambda x: len(x["path"]))

        return mount_plan

    def _build_mount_plan_standard(self) -> _MountPlan:
        """
        Build mount entries for a standard (non-LVM) layout.
        Swap is excluded, it is activated separately, not mounted.
        """
        mount_plan: _MountPlan = [
            {
                "path": p["mount_path"],
                "src": p["active_device"],
                "fstype": _BOOT_FSTYPE if p["name"] == "boot" else _STANDARD_FSTYPE,
            }
            for p in self._partition_plan_map.values()
            if p["name"] != "swap"
        ]

        return mount_plan

    def _build_mount_plan_lvm(self) -> _MountPlan:
        """
        Build mount entries for an LVM layout.

        Sources differ by partition type:
        - LVM members (root, var, home): virtual devices under /dev/mapper, sourced
            from `_partitions_size_map` - which still holds the original names, unlike
            `_partition_plan_map` where they collapsed into a single `lvm_pv` entry.
            Swap is an LVM member too, but it is activated, not mounted.
        - boot: a real partition; device path derived from its number in
            `_partition_plan_map`.
        """
        vg = self._lvm_config.vg_name

        # Build `mount_plan` using list comprehension
        mount_plan: _MountPlan = [
            {
                "path": _mount_path(partition),
                "src": _lvm_device_name(vg, self._lvm_config.get_lv_name(partition)),
                "fstype": _STANDARD_FSTYPE,
            }
            for partition in _LVM_PARTITIONS
            if partition in self._partition_size_map and partition != "swap"
        ]

        # /boot is always a real partition, outside the VG (`PartitionsConfig.boot` is required)
        boot_part = self._partition_plan_map["boot"]
        boot_entry: _MountEntry = {
            "path": boot_part["mount_path"],
            "src": boot_part["active_device"],
            "fstype": _BOOT_FSTYPE,
        }
        mount_plan.append(boot_entry)

        return mount_plan

    def _build_lvm_lv_plan(self) -> _LogicalVolumePlan:
        """
        Calculate the logical volumes size ensuring they're multiple of `_PESIZE_MIB` (rounded down if necessary).
        """
        lvm_plan: _LogicalVolumePlan = []

        for partition in _LVM_PARTITIONS:
            size = self._partition_size_map.get(partition)
            if size:
                lvm_plan.append({"lv": self._lvm_config.get_lv_name(partition), "size": _align_down(size, _PESIZE_MIB)})

        return lvm_plan

    def _get_swap_device(self) -> str | None:
        """
        Resolve the device swap is created and activated on.

        In an LVM layout, swap is a logical volume of the VG, so it is encrypted along with the PV. In a standard
        layout, it is its own partition, or its LUKS mapping when encryption is enabled.

        Returns:
            str | None: The swap device, or None if the config declares no swap.
        """
        if "swap" not in self._partition_size_map:
            return None

        if self._is_lvm:
            return _lvm_device_name(self._lvm_config.vg_name, self._lvm_config.get_lv_name("swap"))

        return self._partition_plan_map["swap"]["active_device"]

    # ----------------------
    # boot helpers
    # ----------------------

    def _build_mkinitcpio_hooks(self, enable_resume: bool) -> list[str]:
        """
        Builds the ordered list of mkinitcpio hooks for a busybox-based initramfs.
        Order is critical: block -> encrypt (optional) -> lvm2 (optional) -> resume (optional) -> filesystems.
        `resume` must find the swap device, so it runs once encrypt and lvm2 have created it, and before root is
        mounted.

        Args:
            enable_resume: Whether the initramfs resumes from a hibernation image in swap.

        Returns:
            list[str]: The hooks, in order.
        """
        hooks = [
            "base",
            "udev",
            "autodetect",
            "microcode",
            "modconf",
            "kms",
            "keyboard",
            "keymap",
            "consolefont",
            "block",
        ]  # Standard Arch busy-box hooks

        if self._is_encrypt:
            hooks.append("encrypt")

        if self._is_lvm:
            hooks.append("lvm2")

        if enable_resume:
            hooks.append("resume")

        hooks.extend(["filesystems", "fsck"])

        return hooks

    def _build_encrypted_root_device(self) -> dict[str, str]:
        """
        Builds a dictionary that contains the physical root encrypted device block, e.g: /dev/vda2,
        the logical device where the root filesystem shall be mounted, e.g: /dev/mapper/crypt_root
        and the container name (e.g: crypt_root).
        """
        lvm_container_name = _encrypted_container_name(_LVM_PARTITION_NAME)
        standard_container_name = _encrypted_container_name("root")

        # Encryption plan will containing something like: {"device": "/dev/vda2", "name": "crypt_root"}
        root_enc_info = next(
            item
            for item in self._build_encryption_plan()
            if item["name"] in (lvm_container_name, standard_container_name)
        )

        physical_device = root_enc_info["device"]
        container_name = root_enc_info["name"]

        # In LVM layouts, `logical_device` will point to the root logical volume (e.g: /dev/mapper/vg0-lv_root)
        # and in standard layouts it will point to the encrypted logical device (e.g: /dev/mapper/crypt_root)
        logical_device = (
            _lvm_device_name(self._lvm_config.vg_name, self._lvm_config.get_lv_name("root"))
            if self._is_lvm
            else _encrypted_device_name("root")
        )

        return {"physical_device": physical_device, "logical_device": logical_device, "container_name": container_name}

    # ----------------------
    # network and security helpers
    # ----------------------

    def _read_wifi_ssid(self) -> str | None:
        """
        Read the SSID of the Wi-Fi network to configure.

        An SSID left in a disabled Wi-Fi config is ignored.

        Returns:
            str | None: The SSID; None when Wi-Fi is disabled.

        Raises:
            ValueError: If Wi-Fi is enabled without SSID, which `WifiConfig` rejects: a keystone bug.
        """
        wifi = self._system_spec.network.wifi
        if not wifi.enabled:
            return None
        if wifi.ssid is None:
            raise ValueError("WiFi is enabled but no SSID is set; contract validation should have rejected it")
        return wifi.ssid

    def _build_root_authorized_key(self) -> str | None:
        """
        Pick root's SSH key, authorized only when SSH is enabled and lets root in. The contract requires the key when
        root logs in with keys only, and warns that it is ignored when root can't log in.

        Returns:
            str | None: The key to authorize for root; None when root gets none.
        """
        ssh = self._system_spec.security.ssh
        if not ssh.enabled or ssh.permit_root_login == SSHPermitRootLoginEnum.NO:
            return None
        return ssh.ssh_root_key

    # ----------------------
    # packages helpers
    # ----------------------

    def _build_gpu_driver_packages(self) -> list[str]:
        """
        Builds the list of packages needed for GPU drivers depending on the user hardware.
        Dynamical detection only will be performed if `packages.video_drivers.mode` is auto, will return
        the user input otherwise.
        """
        match self._system_spec.packages.video_drivers.mode:
            case DriversModeEnum.NONE:
                return []
            case DriversModeEnum.MANUAL:
                return self._system_spec.packages.video_drivers.packages or []
            # The match is exhaustive, which pyright checks (strict): no mode falls through past the last case
            case DriversModeEnum.AUTO:  # pragma: no branch
                packages: list[str] = []
                for vendor, _ in detect_gpus():
                    packages.extend(_GPU_VENDOR_TO_DRIVERS_MAP[vendor])
                # Return a deduplicated list
                return list(dict.fromkeys(packages))

    # ----------------------
    # Secrets
    # ----------------------

    def _build_secrets(self) -> dict[str, str]:
        """
        Build the secrets Ansible reads as `keystone_secrets`. Never logged, printed or passed as extravars.
        """
        user = self._system_spec.system.user
        secrets = {"user_password": user.password}
        if user.root_password is not None:
            secrets["root_password"] = user.root_password

        if self._wifi_ssid is not None:
            passphrase = _required_env_var(self._system_spec.network.wifi.passphrase_env_var, "WiFi")
            secrets["wifi_psk"] = _derive_wifi_psk(self._wifi_ssid, passphrase)

        if self._is_encrypt:
            passphrase_env_var = self._install_spec.disks.encryption.passphrase_env_var
            secrets["luks_passphrase"] = _required_env_var(passphrase_env_var, "Encryption")

        return secrets

    def _build_secret_env_vars(self) -> list[str]:
        """
        Names of the environment variables the enabled features read secrets from.
        These names are passed to `ansible-runner` to prevent Ansible from capturing
        their values in execution artifacts under `private_data_dir/artifacts/` or in the
        `ansible-playbook` cli.
        """
        names: list[str] = []
        if self._system_spec.network.wifi.enabled:
            names.append(self._system_spec.network.wifi.passphrase_env_var)
        if self._is_encrypt:
            names.append(self._install_spec.disks.encryption.passphrase_env_var)
        return names

    # ----------------------
    # Managed logic
    # ----------------------

    def _build_managed(self) -> Managed:
        """
        Build what this run applies because the config declares it, which the state records and a later `apply`
        removes once the config no longer does (ADR-0004, ADR-0011).

        In: what the config declares and what keystone derives from a declaration: `packages.extra`, the packages and
        service of `security.ssh` and of `desktop`, the video drivers (the ones `auto` picks included), `paru` and its
        build dependencies, the shell's package, the authorized SSH keys, and the files named after a config value,
        like the Wi-Fi profile. Out: what keystone always applies (base packages, GRUB, NetworkManager, LUKS keyfiles)
        and the settings files that always exist.

        Built from the values `ansible_vars` already holds, never by running the probes again, so the state records
        exactly what the playbook was given. The base packages are subtracted, so `apply` never removes one, even if
        the config declares it. `Managed` sorts its lists and drops duplicates, so two runs that apply the same thing
        record the same `Managed`.

        Returns:
            Managed: The packages, services, authorized keys and files this run applies from the config.
        """
        return Managed(
            packages=self._build_managed_packages(),
            services=self._build_managed_services(),
            authorized_keys=self._build_managed_keys(),
            files=self._build_managed_files(),
        )

    def _build_managed_packages(self) -> list[str]:
        """
        List the packages this run installs because the config declares them, directly (`packages.extra`) or through
        a setting that needs them: the video drivers, the user's shell, `openssh` with SSH, paru and its dependencies,
        and the desktop environment's packages. Each comes from the same constant the role's variables do, so the state
        records what the playbook installs.

        The packages keystone installs on every system are left out, so `apply` never removes one, even if the config
        declares it too (ADR-0011).

        Returns:
            list[str]: The package names.
        """
        packages = list(self._system_spec.packages.extra)
        packages.extend(self._gpu_driver_packages)
        packages.append(self._system_spec.system.user.shell)

        if self._system_spec.security.ssh.enabled:
            packages.append(_SSH_PACKAGE)

        if self._system_spec.packages.install_paru:
            packages.append(_PARU_PACKAGE)
            packages.extend(_PARU_DEPENDENCIES)

        desktop = self._system_spec.desktop.environment
        if desktop != DesktopEnvEnum.NONE:
            packages.extend(_DESKTOP_ENV_PACKAGES[desktop])

        return [package for package in packages if package not in _ALWAYS_INSTALLED_PACKAGES]

    def _build_managed_services(self) -> list[str]:
        """
        List the services this run enables because the config declares a setting that needs them: `sshd` with SSH, and
        the desktop environment's display manager. NetworkManager, enabled on every system, is left out.

        Returns:
            list[str]: The service names.
        """
        services: list[str] = []
        if self._system_spec.security.ssh.enabled:
            services.append(_SSH_SERVICE)

        desktop = self._system_spec.desktop.environment
        if desktop != DesktopEnvEnum.NONE:
            services.append(_DESKTOP_ENV_SERVICE[desktop])

        return services

    def _build_managed_keys(self) -> list[AuthorizedKey]:
        """
        List the SSH keys this run authorizes: the user's when SSH is enabled, and root's when SSH also lets root in
        (`_build_root_authorized_key`). Keys added to `authorized_keys` by hand are never recorded.

        Returns:
            list[AuthorizedKey]: Each key with the user it is authorized for.
        """
        ssh = self._system_spec.security.ssh
        keys: list[AuthorizedKey] = []

        if ssh.enabled and ssh.ssh_key:
            keys.append(AuthorizedKey(user=self._system_spec.system.user.name, key=ssh.ssh_key))

        if self._root_authorized_key is not None:
            keys.append(AuthorizedKey(user="root", key=self._root_authorized_key))

        return keys

    def _build_managed_files(self) -> list[Path]:
        """
        List the files this run writes whose name comes from the config, which only the state can find again once the
        config changes: the Wi-Fi profile, named after its SSID. Each comes from the helper the role's variables are
        built with, so the state records the path the playbook writes.

        Returns:
            list[Path]: The files' paths on the installed system.
        """
        files: list[Path] = []
        if self._wifi_ssid is not None:
            files.append(_wifi_profile_path(self._wifi_ssid))
        return files
