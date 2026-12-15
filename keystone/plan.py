"""
Parsing of the user input into serialized data that Ansible can understand.

This module exposes `Plan` object that will be consumed by Ansible through `runner` module.
"""

# TODO: Avoid importing `convert_size_to_bytes` from `contract`. Maybe move those functions to `helpers` module

from hashlib import pbkdf2_hmac
from pathlib import Path
from typing import Any, NotRequired, TypedDict, assert_never

from .contract import (
    MACHINE_FILE,
    REST_OF_DISK_KEYWORD,
    DesktopEnvEnum,
    DriversModeEnum,
    InstallSpec,
    MachineConfig,
    SystemSpec,
    convert_size_to_bytes,
)
from .probe import (
    DISK_SENTINEL,
    detect_gpus,
    disk_usable_space,
    env_var,
    is_boot_efi,
    list_crypt_devices,
    list_volume_groups,
    wifi_interface,
)

# Partition and filesystem related constants
_FIRST_PARTITION_START_MIB = 1
_PARTED_UNIT = "MiB"
_SYSTEM_ROOT = "/mnt"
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


# ----------------------
# Helper functions
# ----------------------


def _bytes_to_mib(b: int) -> int:
    """
    Convert bytes to MiB.
    """
    return b // (1024**2)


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
        return _SYSTEM_ROOT

    return _SYSTEM_ROOT + "/" + partition_name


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
    flags: NotRequired[list]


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
        self, install: InstallSpec, system: SystemSpec, machine: MachineConfig, clone_from: Path | None = None
    ) -> None:
        """
        Initialize calculations and build variables for Ansible runner.
        """
        self._install = install
        self._system = system
        self._machine = machine
        self._clone_from = clone_from

        # Base disk-related flags and variables
        self._disk = self._install.disks.disk
        self._is_lvm = self._install.disks.layout == "lvm"
        self._is_encrypt = self._install.disks.encryption.enabled
        self._is_boot_efi = is_boot_efi()
        self._lvm_config = self._install.disks.lvm_config
        self._disk_total_usable_bytes = disk_usable_space(self._disk, self._is_encrypt, self._is_lvm)

        # Key-value maps containing partition name as key and size as value
        self._partition_size_map = self._calculate_partition_size()
        self._partition_size_map_lvm = self._calculate_lvm_partition_size()

        # Partitioning data used as source of truth for downstream plan generators (`_MountPlan`, `_EncryptionPlan`)
        self._partition_plan = self._build_partition_plan()
        self._partition_plan_map = {p["name"]: p for p in self._partition_plan}

        # Main output payload consumed by `runner`
        self.ansible_vars = self._build_plan()

        # Kept apart from `ansible_vars`, which ansible-runner records on the command line and in its artifacts
        self.secrets = self._build_secrets()
        self.secret_env_vars = self._build_secret_env_vars()

    def _calculate_partition_size(self) -> _PartitionSizeMap:
        """
        Parses user input sizes (i.e "50 MiB") into exact MiB integers, dinamically resolving "100%FREE".
        Returns a key-value map where key is the partition name and value is the size.
        """
        partition_size_map = {}
        allocated_bytes = 0
        dynamic_partition = None

        partitions_raw = self._install.disks.partitions.model_dump(exclude_none=True)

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
        Combines all `_LVM_PARTITIONS` into one single partition that will be used to create LVM Physical Volume.
        Returns a key-value map where key is the partition name and value is the size.
        """
        partition_size_map_lvm = self._partition_size_map.copy()
        partition_size_map_lvm[_LVM_PARTITION_NAME] = _PESIZE_MIB

        # Ensure that the PV has enough space for LUKS container + VG
        if self._is_encrypt:
            partition_size_map_lvm[_LVM_PARTITION_NAME] += _LUKS_CONTAINER_SIZE_MIB

        for partition in _LVM_PARTITIONS:
            if partition in self._partition_size_map:
                del partition_size_map_lvm[partition]
                partition_size_map_lvm[_LVM_PARTITION_NAME] += self._partition_size_map.get(partition, 0)

        return partition_size_map_lvm

    def _get_active_device(self, part_name: str, part_number: int) -> str:
        """
        Returns the final block device path for a given partition.
        Resolves to the LUKS mapper device when encryption is enabled, for every partition except /boot (swap
        included); otherwise returns the raw partition device path.
        """
        raw_device = _partition_device_name(self._disk, part_number)

        if self._is_encrypt and part_name != "boot":
            return _encrypted_device_name(part_name)

        return raw_device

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

    def _build_partition_plan(self) -> _PartitionPlan:
        """
        Builds a sequential list of dictionaries ready to be consumed by Ansible's `parted` module.
        """
        partition_plan = []
        current_start_mib = _FIRST_PARTITION_START_MIB
        current_part_number = 1
        selected_partitions = self._partition_size_map_lvm if self._is_lvm else self._partition_size_map
        label = "gpt" if self._is_boot_efi else "msdos"  # Parted partition scheme

        for part_name, part_size in selected_partitions.items():
            partition: _PartitionEntry = {
                "number": current_part_number,
                "device": _partition_device_name(self._disk, current_part_number),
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

    def _build_lvm_lv_plan(self) -> _LogicalVolumePlan:
        """
        Calculate the logical volumes size ensuring they're multiple of `_PESIZE_MIB` (rounded down if necessary).
        """
        lvm_plan = []

        for partition in _LVM_PARTITIONS:
            size = self._partition_size_map.get(partition)
            if size:
                lvm_plan.append({"lv": self._lvm_config.get_lv_name(partition), "size": _align_down(size, _PESIZE_MIB)})

        return lvm_plan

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

    def _build_encrypted_root_device(self, encryption_plan: _EncryptionPlan) -> dict[str, str]:
        """
        Builds a dictionary that contains the physical root encrypted device block, e.g: /dev/vda2,
        the logical device where the root filesystem shall be mounted, e.g: /dev/mapper/crypt_root
        and the container name (e.g: crypt_root).
        """
        lvm_container_name = _encrypted_container_name(_LVM_PARTITION_NAME)
        standard_container_name = _encrypted_container_name("root")

        # Encryption plan will containing something like: {"device": "/dev/vda2", "name": "crypt_root"}
        root_enc_info = next(
            (item for item in encryption_plan if item["name"] in (lvm_container_name, standard_container_name)),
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

    def _build_gpu_driver_packages(self) -> list[str]:
        """
        Builds the list of packages needed for GPU drivers depending on the user hardware.
        Dynamical detection only will be performed if `packages.video_drivers.mode` is auto, will return
        the user input otherwise.
        """
        match self._system.packages.video_drivers.mode:
            case DriversModeEnum.NONE:
                return []
            case DriversModeEnum.MANUAL:
                return self._system.packages.video_drivers.packages or []
            case DriversModeEnum.AUTO:
                packages = []
                for vendor, _ in detect_gpus():
                    packages.extend(_GPU_VENDOR_TO_DRIVERS_MAP[vendor])
                # Return a deduplicated list
                return list(dict.fromkeys(packages))
            case unknown:  # pragma: no cover - exhaustiveness guard, unreachable by construction
                assert_never(unknown)

    def _build_plan(self) -> dict[str, Any]:
        """
        Builds the final dictionary to pass to ansible-runner.
        """
        # Both config specs keep the top-level sections as it was a single config file
        plan = {
            **self._install.model_dump(exclude_none=True),
            **self._system.model_dump(exclude_none=True, exclude=_SECRET_SYSTEM_FIELDS),
        }

        plan["parted_unit"] = _PARTED_UNIT
        plan["system_root"] = _SYSTEM_ROOT
        plan["disk_sentinel_path"] = str(DISK_SENTINEL)
        plan["is_boot_efi"] = self._is_boot_efi
        plan["lvm_enabled"] = self._is_lvm
        plan["machine_file"] = {"path": str(MACHINE_FILE), "content": self._machine.render()}

        # Clone the local repo as the user's working copy, where `machine.yml` points (`--clone-to` or the default)
        if self._clone_from is not None:
            plan["working_copy"] = {
                "source": str(self._clone_from),
                "dest": self._machine.repo,
                "version": self._machine.ref,
            }

        # Swap-related vars
        swap_device = self._get_swap_device()
        plan["swap_device"] = swap_device
        # Resume from hibernation wherever the initramfs can reach swap before mounting root. Not in an encrypted
        # standard layout: crypt_swap is unlocked from a keyfile on root through crypttab, and the busybox initramfs
        # only unlocks root's container (https://github.com/jcorgue/keystone/issues/97)
        enable_resume = swap_device is not None and (self._is_lvm or not self._is_encrypt)
        plan["enable_resume"] = enable_resume

        # Dynamic calculations
        plan["mkinitcpio_hooks"] = self._build_mkinitcpio_hooks(enable_resume)
        plan["partition_plan"] = self._partition_plan
        plan["mount_plan"] = self._build_mount_plan()
        plan["gpu_drivers_packages"] = self._build_gpu_driver_packages()
        # Volume groups on the target disk, which the wipe removes whatever their name. Validation rejects any that also
        # spans another disk, so removing them touches no other disk
        plan["vgs_to_wipe"] = sorted(vg for vg, devices in list_volume_groups().items() if self._disk in devices)
        # LUKS containers open on the target disk, at any depth. The wipe closes them after removing the volume groups,
        # which may live on one of them
        plan["crypts_to_close"] = list_crypt_devices(self._disk)

        # Desktop environment selection
        selected_de = self._system.desktop.environment
        if selected_de != DesktopEnvEnum.NONE:
            plan["de_packages"] = _DESKTOP_ENV_PACKAGES[selected_de]
            plan["dm_service"] = _DESKTOP_ENV_SERVICE[selected_de]

        # Detect the Wi-Fi interface
        if self._system.network.wifi.enabled:
            plan["wifi_iface"] = wifi_interface()

        # Crypt-specific variables
        if self._is_encrypt:
            encryption_plan = self._build_encryption_plan()
            root_device = self._build_encrypted_root_device(encryption_plan)
            plan["encryption_plan"] = encryption_plan
            plan["encryption_root_device"] = root_device
            # The initramfs opens the root container; the others are opened at boot from crypttab, with a keyfile
            plan["non_root_encryption_plan"] = [
                entry for entry in encryption_plan if entry["name"] != root_device["container_name"]
            ]

        # LVM-specific variables
        if self._is_lvm:
            lvm_part = self._partition_plan_map[_LVM_PARTITION_NAME]
            plan["lvm_pesize"] = _PESIZE_MIB
            plan["lvm_volumes_plan"] = self._build_lvm_lv_plan()
            plan["lvm_pv_device"] = lvm_part["active_device"]

        return plan

    def _build_secrets(self) -> dict[str, str]:
        """
        Build the secrets Ansible reads as `keystone_secrets`. Never logged, printed or passed as extravars.
        """
        user = self._system.system.user
        secrets = {"user_password": user.password}
        if user.root_password is not None:
            secrets["root_password"] = user.root_password

        wifi = self._system.network.wifi
        if wifi.enabled:
            # `WifiConfig` rejects an enabled config without SSID; reaching this is a keystone bug.
            if wifi.ssid is None:
                raise ValueError("WiFi is enabled but no SSID is set; contract validation should have rejected it")
            secrets["wifi_psk"] = _derive_wifi_psk(wifi.ssid, _required_env_var(wifi.passphrase_env_var, "WiFi"))

        if self._is_encrypt:
            passphrase_env_var = self._install.disks.encryption.passphrase_env_var
            secrets["luks_passphrase"] = _required_env_var(passphrase_env_var, "Encryption")

        return secrets

    def _build_secret_env_vars(self) -> list[str]:
        """
        Names of the environment variables the enabled features read secrets from.
        These names are passed to `ansible-runner` to prevent Ansible from capturing
        their values in execution artifacts under `private_data_dir/artifacts/` or in the
        `ansible-playbook` cli.
        """
        names = []
        if self._system.network.wifi.enabled:
            names.append(self._system.network.wifi.passphrase_env_var)
        if self._is_encrypt:
            names.append(self._install.disks.encryption.passphrase_env_var)
        return names
