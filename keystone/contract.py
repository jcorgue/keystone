"""
Pydantic models defining the config contract of a keystone repo.

Each file of the repo has its root model: `RepoManifest` (`keystone.yml`), `InstallSpec` (`hosts/<host>/install.yml`)
and `SystemSpec` (`hosts/<host>/system.yml`).
"""

# TODO: Raise custom exception on _convert_size_to_bytes()
# TODO: Add support for multiple PVs in LVM
# TODO: Implement support for files in `PackagesConfig.extra` to bulk load packages
# TODO: Validate wifi.ssid using a pattern instead of a raw str
# TODO: Type size arguments in converting functions (i.e `convert_size_to_bytes`)
#       so the get Size types instead of raw strings
# TODO: Raise a warning when video_drivers.mode is not manual but video_drivers.packages is set (it is ignored)
# TODO: Add gnome-minimal to desktop environment options (Gnome but with few packages instead all the Gnome suite)

from __future__ import annotations

import re
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import yaml
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import Version
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from .__version__ import __version__
from .exceptions import (
    ConfigFileNotFound,
    HostNotFound,
    IncompatibleKeystoneVersion,
    InvalidConfig,
    InvalidRepo,
    InvalidYAMLConfigFile,
    ProbeFailed,
    UnreadableConfigFile,
    UnsupportedSchemaVersion,
)
from .probe import (
    detect_gpus,
    disk_exists,
    disk_usable_space,
    env_var,
    is_legacy_nvidia_gpu,
    keymap_exists,
    list_volume_groups,
    locale_exists,
    packages_not_found,
    pacman_sync_dbs_present,
    timezone_exists,
    wifi_interface,
)

# ----------------------
# Constants
# ----------------------

# Repo layout (ADR-0002): <repo>/keystone.yml and <repo>/hosts/<host>/{install,system}.yml
MANIFEST_FILE = "keystone.yml"
HOSTS_DIR = "hosts"
INSTALL_FILE = "install.yml"
SYSTEM_FILE = "system.yml"

# Machine-local config on the installed system (ADR-0008), not to be confused with the repo manifest
MACHINE_FILE = Path("/etc/keystone/machine.yml")
_MACHINE_FILE_HEADER = (
    "# Written by `keystone install`: the config repo, ref and host this machine follows.\n# Editable by hand.\n"
)

# Manifest values
CONFIG_SCHEMA_VERSION = 1
"""Config schema the models in this module describe, and the one `keystone init` writes."""
_SUPPORTED_SCHEMA_VERSIONS = frozenset({CONFIG_SCHEMA_VERSION})
"""Config schemas this keystone version reads. Bumped only on breaking format changes (see architecture.md)."""

_UNIT_MULTIPLIERS_MAP = {"MIB": 1024**2, "GIB": 1024**3}
"""Map with the number of bytes of different bytes units such as MiB or GiB."""

# Partition minimum sizes
_MIN_BOOT_SIZE_BYTES = 512 * _UNIT_MULTIPLIERS_MAP["MIB"]  # Min. /boot partition size - 512 MiB
_MIN_ROOT_SIZE_BYTES = 10 * _UNIT_MULTIPLIERS_MAP["GIB"]  # Min. / partition size - 10 GiB
_MIN_SWAP_SIZE_BYTES = 512 * _UNIT_MULTIPLIERS_MAP["MIB"]  # Min. swap partition size - 512 MiB
_MIN_HOME_SIZE_BYTES = 1 * _UNIT_MULTIPLIERS_MAP["GIB"]  # Min. /home partition size - 1 GiB
_MIN_VAR_SIZE_BYTES = 2 * _UNIT_MULTIPLIERS_MAP["GIB"]  # Min. /var partition size - 2 GiB

_MIN_SIZE_MAP = {
    "root": _MIN_ROOT_SIZE_BYTES,
    "boot": _MIN_BOOT_SIZE_BYTES,
    "swap": _MIN_SWAP_SIZE_BYTES,
    "home": _MIN_HOME_SIZE_BYTES,
    "var": _MIN_VAR_SIZE_BYTES,
}
"""Map used to dinamically calculate the minimum size of the partition that chose `REST_OF_DISK_KEYWORD`."""

# Disk defaults
_DEFAULT_ENCRYPTION_ENABLED = False

# LVM default config
_DEFAULT_LVM_VG = "vg0"
_DEFAULT_LVM_LV_ROOT = "lv_root"
_DEFAULT_LVM_LV_SWAP = "lv_swap"
_DEFAULT_LVM_LV_HOME = "lv_home"
_DEFAULT_LVM_LV_VAR = "lv_var"

# System defaults
_DEFAULT_LOCALE = "en_US.UTF-8"
_DEFAULT_TIME_REGION = "UTC"
_DEFAULT_KEYMAP = "us"

# Security defaults
_DEFAULT_SSH_PORT = 22
_DEFAULT_SSH_ENABLED = False
_DEFAULT_LUKS_PASSPHRASE_ENV_VAR = "KEYSTONE_LUKS_PASSPHRASE"
_DEFAULT_PSK_PASSPHRASE_ENV_VAR = "KEYSTONE_WIFI_PSK"

# Packages defaults
_DEFAULT_INSTALL_PARU = False

# Network defaults
_DEFAULT_HOSTNAME = "keystone"
_DEFAULT_IF_NAMES = False
_DEFAULT_WIFI_ENABLED = False

REST_OF_DISK_KEYWORD = "100%FREE"
"""Special value used by the user to choose all the remaining space in a partition."""

# ----------------------
# Patterns
# ----------------------

_PASSWORD_HASH_PATTERN = re.compile(r"^\$6\$[^$]+\$.+$")
"""
SHA-512 crypt hash, e.g. output of `mkpasswd -m sha-512` or Ansible's password_hash() filter. Format: $6$<salt>$<hash>
"""

_DNS_LABEL = r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
"""RFC 1123 label: 1-63 alphanumeric characters or hyphens, no leading/trailing hyphen."""

_HOSTNAME_PATTERN = re.compile(rf"^{_DNS_LABEL}$")
"""Static hostname: a single label. The domain is configured apart and appended to build the FQDN."""

_DOMAIN_PATTERN = re.compile(rf"^{_DNS_LABEL}(\.{_DNS_LABEL})*$")
"""Domain: one or more labels separated by dots."""

_SSID_PATTERN = re.compile(r"^[\x20-\x7E]{1,32}$")
"""IEEE 802.11 SSID: printable ASCII characters, 1-32 characters."""

_USERNAME_PATTERN = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
"""POSIX portable username: lowercase start, alphanumeric/underscore/hyphen, <=32 chars"""

_SSH_PUBKEY_PATTERN = re.compile(
    r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521) "
    r"[A-Za-z0-9+/]+=*(\s+.*)?$"
)
"""Minimal shape check for an SSH public key line (not a full parser)"""

_PACKAGE_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._+-]*$")
"""Legal Arch package name characters (pacman's own naming rules)"""

_SIZE_PATTERN = re.compile(r"^(?P<size>\d+)\s+(?P<unit>MiB|GiB)$", re.IGNORECASE)
"""Size pattern. The size and the unit will be captured independently in `size` and `unit` named-groups. E.g: 512 MiB"""

_LVM_NAME_PATTERN = re.compile(r"^(?!(?:\.|\.\.|snapshot|pvmove)$)[a-zA-Z0-9_.+][a-zA-Z0-9_\-.+]*$")
"""
LVM name pattern. Enforces lvm(8) rules: allowed characters (a-z, A-Z, 0-9, +, _, ., -),
cannot begin with a hyphen, and cannot be a reserved name (., .., snapshot, pvmove).
"""


# ----------------------
# Enum types
# ----------------------


class PartitionLayoutEnum(StrEnum):
    """Different available partition layouts."""

    STANDARD = "standard"
    LVM = "lvm"


class ShellEnum(StrEnum):
    """Shell eligible as default shell by user."""

    BASH = "bash"
    ZSH = "zsh"
    FISH = "fish"


class SSHPermitRootLoginEnum(StrEnum):
    """Eligible options for `PermitRootLogin` sshd config keyword."""

    YES = "yes"
    NO = "no"
    PROHIBIT_PASSWORD = "prohibit-password"


class DesktopEnvEnum(StrEnum):
    """Eligible desktop environments."""

    GNOME = "gnome"
    KDE = "kde"
    NONE = "none"


class DriversModeEnum(StrEnum):
    """Eligible drivers installation mode."""

    AUTO = "auto"
    MANUAL = "manual"
    NONE = "none"


_DEFAULT_PARTITION_LAYOUT = PartitionLayoutEnum.LVM
_DEFAULT_SHELL = ShellEnum.BASH
_DEFAULT_SSH_PERMIT_ROOT_LOGIN = SSHPermitRootLoginEnum.NO
_DEFAULT_DESKTOP_ENV = DesktopEnvEnum.NONE
_DEFAULT_DRIVERS_MODE = DriversModeEnum.NONE


# ----------------------
# Helper functions
# ----------------------


def convert_size_to_bytes(size: str | None) -> int:
    """
    Convert an optional string with pattern "XX MiB|GiB" into bytes.

    Args:
        size (str | None): A string matching the pattern `_SIZE_PATTERN` or None.

    Returns:
        int: Returns an integer with the size in bytes or 0 if size is None.
    """
    if size is None:
        return 0

    m = _SIZE_PATTERN.match(size)

    # The size pattern is already validated by `PartitionsConfig`,
    # just double check for cases when it's used outside the models
    if m is None:
        raise ValueError(f"'{size}' does not match the expected size format")

    size_int = int(m["size"])
    unit_upper = m["unit"].upper()

    return size_int * _UNIT_MULTIPLIERS_MAP[unit_upper]


def _format_bytes(size_bytes: int) -> str:
    """
    Format a byte count into a human-readable MiB/GiB string for messages.

    From 1 GiB up, GiB with at most two decimals; below, whole MiB. Both are truncated, never rounded up, so an
    available size is never overstated.

    Args:
        size_bytes (int): Integer with a bytes size.

    Returns:
        str: A string like "512 MiB", "40 GiB" or "48.5 GiB".
    """
    gib = _UNIT_MULTIPLIERS_MAP["GIB"]
    mib = _UNIT_MULTIPLIERS_MAP["MIB"]

    if size_bytes >= gib:
        hundredths = size_bytes * 100 // gib
        return f"{hundredths // 100}.{hundredths % 100:02d}".rstrip("0").rstrip(".") + " GiB"

    return f"{size_bytes // mib} MiB"


# ----------------------
# Validation functions
# ----------------------


def _pattern_validator(pattern: re.Pattern[str], err_msg: str) -> Callable[[str], str]:
    """
    Build a validator function that enforces a regex pattern.

    Args:
        pattern: Compiled regex the value must fully match.
        err_msg: Error message raised when the value does not match. May include
            a `{value}` placeholder, filled in with the offending value.

    Returns:
        A callable suitable for `Annotated[str, AfterValidator(...)]`.
    """

    def _validate(value: str) -> str:
        if not pattern.match(value):
            raise ValueError(err_msg.format(value=value))
        return value

    return _validate


def _default_if_none(default_value: Any) -> Callable[[Any], Any]:
    """
    Build a function that coerce a None value into a default value.
    Use to set the default value instead to raise an error when user
    leave empty a field that expect a series of values only.

    Args:
        default_value (Any): Default value to parse the null value.

    Returns:
        A callable suitable for `Annotated[str, BeforeValidator(...)]`.
    """

    def _coerce(value: Any) -> Any:
        return default_value if value is None else value

    return _coerce


def _size_validator(pattern: re.Pattern[str], min_size_bytes: int, err_msg: str) -> Callable[[str], str]:
    """
    Build a validator function that enforces a pattern and a minimum size.

    Args:
        pattern: Compiled regex the value must fully match.
        min_size_bytes: The absolute minimum size in bytes allowed for this field.
        err_msg: Error message raised when the value does not match the pattern.
            May include a `{value}` placeholder, filled in with the offending value.

    Returns:
        A callable suitable for `Annotated[str, AfterValidator(...)]`.
    """

    def _validate(value: str) -> str:
        # Avoid validation for the literal string `REST_OF_DISK_KEYWORD`
        # The validation will be performed in `DiskConfig.validate_sematic` after the remaining space is calculated
        if value == REST_OF_DISK_KEYWORD:
            return value

        m = pattern.match(value)
        if m is None:
            raise ValueError(err_msg.format(value=value))

        # Parsed without extra validation - the pattern already guarantees expected input
        size_bytes = convert_size_to_bytes(value)

        if size_bytes < min_size_bytes:
            raise ValueError(f"'{value}' is below the minimum size of {_format_bytes(min_size_bytes)} for this field")

        return value

    return _validate


def _is_schema_only(info: ValidationInfo) -> bool:
    """
    Return whether semantic (live-system) validation should be skipped.

    Context is optional. `SystemSpec.model_validate(data)` with no context at all means full validation.
    To skip semantic checks: `SystemSpec.model_validate(data, context={"schema_only": True})`

    Args:
        info: The ValidationInfo passed into a field_validator/model_validator.

    Returns:
        True if semantic checks should be skipped, False otherwise.
    """
    if info.context is None:
        return False
    return bool(info.context.get("schema_only", False))


def _require_env_var(name: str, feature: str) -> None:
    """
    Ensure that a secret environment variable is set and non-empty.

    Environment variables are live-system state: callers must skip this under `schema_only`.

    Args:
        name: Name of the environment variable.
        feature: Human-readable feature that needs it, used in the error message.

    Raises:
        ValueError: If the variable is unset or empty.
    """
    if env_var(name) is None:
        raise ValueError(
            f"You must set the environment variable '{name}' to enable {feature}. "
            f"E.g: `{name}=<secret> keystone install`"
        )


def _require_packages_exist(names: list[str]) -> None:
    """
    Ensure every name resolves in the official repositories (packages, groups or providers).

    Checked during validation so a typo fails before the install wipes any disk. Querying pacman is live-system
    state: callers must skip this under `schema_only`.

    Args:
        names: Package names as written in the config.

    Raises:
        ValueError: If the sync databases are missing, pacman can't be queried, or a name doesn't resolve.
    """
    if not pacman_sync_dbs_present():
        raise ValueError(
            "pacman sync databases are missing, so packages can't be checked. Run `pacman -Sy` first "
            "(bootstrap.sh does it on the ISO), or validate with --schema-only."
        )

    try:
        missing = packages_not_found(names)
    except ProbeFailed as e:
        raise ValueError(f"Could not check packages with pacman: {e}") from e

    if missing:
        raise ValueError(f"Not found in the official repositories: {', '.join(missing)}")


# ----------------------
# Pattern validate types
# ----------------------


def _build_size_validator(min_size_bytes: int) -> AfterValidator:
    """
    Builds the Pydantic AfterValidator logic, parameterized by its minimum size to avoid code repetition in Size types.
    """
    return AfterValidator(
        _size_validator(
            pattern=_SIZE_PATTERN,
            min_size_bytes=min_size_bytes,
            err_msg="'{value}' is not a valid size. Use pattern: '<size> MiB|GiB'. E.g: 150 GiB",
        )
    )


SizeBoot = Annotated[str, _build_size_validator(min_size_bytes=_MIN_BOOT_SIZE_BYTES)]
SizeRoot = Annotated[str, _build_size_validator(min_size_bytes=_MIN_ROOT_SIZE_BYTES)]
SizeSwap = Annotated[str, _build_size_validator(min_size_bytes=_MIN_SWAP_SIZE_BYTES)]
SizeHome = Annotated[str, _build_size_validator(min_size_bytes=_MIN_HOME_SIZE_BYTES)]
SizeVar = Annotated[str, _build_size_validator(min_size_bytes=_MIN_VAR_SIZE_BYTES)]

LVMName = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_LVM_NAME_PATTERN,
            err_msg="'{value}' is not a valid LVM name. Must contain only letters, numbers, "
            "underscores, periods, or plus signs, cannot start with a hyphen, "
            "and cannot be a reserved name (such as '.', '..', 'snapshot', or 'pvmove').",
        )
    ),
]

Hostname = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_HOSTNAME_PATTERN,
            err_msg="'{value}' is not a valid hostname (a single RFC 1123 label: up to 63 alphanumeric "
            "characters or hyphens, no leading/trailing hyphen, no dots; set the domain in `network.domain`)",
        )
    ),
]

Domain = Annotated[
    str,
    AfterValidator(_pattern_validator(pattern=_DOMAIN_PATTERN, err_msg="'{value}' is not a valid domain")),
]

Username = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_USERNAME_PATTERN,
            err_msg="'{value}' is not a valid username "
            "(lowercase start, alphanumeric/underscore/hyphen, max 32 characters)",
        )
    ),
]

PasswordHash = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_PASSWORD_HASH_PATTERN,
            err_msg="system.password must be a SHA-512 crypt hash (format: $6$<salt>$<hash>), "
            "never a plaintext password. Generate one with `mkpasswd -m sha-512`",
        )
    ),
]

WiFiSSID = Annotated[
    str,
    Field(pattern=_SSID_PATTERN.pattern, description="WiFi network name (SSID)"),
]

SSHPublicKey = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_SSH_PUBKEY_PATTERN,
            err_msg="security.ssh.ssh_key must be a public key line (e.g. 'ssh-ed25519 "
            "AAAA... user@host'), never a private key",
        )
    ),
]

PackageName = Annotated[
    str,
    AfterValidator(_pattern_validator(pattern=_PACKAGE_NAME_PATTERN, err_msg="'{value}' is not a valid package name")),
]

SSHPermitRootLogin = Annotated[
    SSHPermitRootLoginEnum, BeforeValidator(_default_if_none(_DEFAULT_SSH_PERMIT_ROOT_LOGIN))
]

PartitionLayout = Annotated[PartitionLayoutEnum, BeforeValidator(_default_if_none(_DEFAULT_PARTITION_LAYOUT))]
Shell = Annotated[ShellEnum, BeforeValidator(_default_if_none(_DEFAULT_SHELL))]
DesktopEnv = Annotated[DesktopEnvEnum, BeforeValidator(_default_if_none(_DEFAULT_DESKTOP_ENV))]
DriversMode = Annotated[DriversModeEnum, BeforeValidator(_default_if_none(_DEFAULT_DRIVERS_MODE))]
ExtraPackages = Annotated[list[PackageName], BeforeValidator(_default_if_none([]))]

# ----------------------
# Models
# ----------------------


class _StrictModel(BaseModel):
    """
    Base of every contract model: unknown keys fail validation at their location instead of being ignored.

    Catches typos (`dekstop_env`) and keys placed in the wrong file (`install.yml` vs `system.yml`).
    """

    model_config = ConfigDict(extra="forbid")


class EncryptionConfig(_StrictModel):
    """
    LUKS full-disk encryption settings.
    """

    enabled: bool = _DEFAULT_ENCRYPTION_ENABLED
    passphrase_env_var: str = _DEFAULT_LUKS_PASSPHRASE_ENV_VAR

    @model_validator(mode="after")
    def check_envvar_exists(self, info: ValidationInfo) -> EncryptionConfig:
        """
        Ensure that `passphrase_env_var` is set when encryption is enabled.

        Skipped when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            ValueError: If encryption is enabled but the environment variable is unset or empty.
        """
        if self.enabled and not _is_schema_only(info):
            _require_env_var(self.passphrase_env_var, "encryption")
        return self


class LVMConfig(_StrictModel):
    """
    LVM configuration.
    """

    vg_name: LVMName = _DEFAULT_LVM_VG
    lv_root_name: LVMName = _DEFAULT_LVM_LV_ROOT
    lv_swap_name: LVMName = _DEFAULT_LVM_LV_SWAP
    lv_home_name: LVMName = _DEFAULT_LVM_LV_HOME
    lv_var_name: LVMName = _DEFAULT_LVM_LV_VAR

    @model_validator(mode="after")
    def validate_unique_lv_names(self) -> LVMConfig:
        """
        Check that each logical volume has a distinct name within the volume group.

        Raises:
            ValueError: If two or more LV fields share a name.
        """
        fields_by_name: dict[str, list[str]] = {}
        for field, name in self.model_dump(exclude={"vg_name"}).items():
            fields_by_name.setdefault(name, []).append(field)

        for name, fields in fields_by_name.items():
            if len(fields) > 1:
                raise ValueError(f"Duplicate LV name '{name}' in {', '.join(fields)}")
        return self

    def get_lv_name(self, partition: str) -> str:
        """Return the configured LV name for a given partition."""
        mapping = {
            "root": self.lv_root_name,
            "swap": self.lv_swap_name,
            "var": self.lv_var_name,
            "home": self.lv_home_name,
        }
        if partition not in mapping:
            raise KeyError(f"'{partition}' has no configured LV name")
        return mapping[partition]


class PartitionsConfig(_StrictModel):
    """
    Partition size settings.
    """

    boot: SizeBoot
    swap: SizeSwap | None = None
    root: SizeRoot
    var: SizeVar | None = None
    home: SizeHome | None = None

    @model_validator(mode="after")
    def validate_single_rest_of_disk(self) -> PartitionsConfig:
        """
        Check that at most one partition takes the rest of the disk. Needs no live system, so it runs in schema-only
        validation too.

        Raises:
            ValueError: If more than one partition uses `REST_OF_DISK_KEYWORD`.
        """
        sizes = self.model_dump(exclude_none=True).values()
        if list(sizes).count(REST_OF_DISK_KEYWORD) > 1:
            raise ValueError(f"Only one partition can use the value '{REST_OF_DISK_KEYWORD}'")
        return self


class DiskConfig(_StrictModel):
    """
    Disk selection and partition layout.
    """

    disk: str
    layout: PartitionLayout = _DEFAULT_PARTITION_LAYOUT
    partitions: PartitionsConfig
    lvm_config: LVMConfig = Field(default_factory=LVMConfig)
    encryption: EncryptionConfig = Field(default_factory=EncryptionConfig)

    @model_validator(mode="after")
    def validate_selected_sizes(self, info: ValidationInfo) -> DiskConfig:
        """
        Check the disk exists and has room for the requested partitions.

        Skipped entirely when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            ValueError: If the disk doesn't exist, or the requested partitions exceed the disk's available space.
        """
        if _is_schema_only(info):
            return self

        if not disk_exists(self.disk):
            raise ValueError(f"Disk '{self.disk}' was not found on this machine")

        is_lvm = self.layout == "lvm"
        requested_bytes = 0
        available_bytes = disk_usable_space(self.disk, is_encrypted=self.encryption.enabled, is_lvm=is_lvm)

        partition_dict = self.partitions.model_dump(exclude_none=True)
        dynamic_partition = ""

        # Iterate over all the partitions to calculate all the bytes
        for partition, size in partition_dict.items():
            # At most one, by `PartitionsConfig.validate_single_rest_of_disk`
            if size == REST_OF_DISK_KEYWORD:
                dynamic_partition = partition
                continue

            requested_bytes += convert_size_to_bytes(size)

        if requested_bytes > available_bytes:
            raise ValueError(
                f"Requested partitions total {_format_bytes(requested_bytes)} but "
                f"'{self.disk}' only has {_format_bytes(available_bytes)} available"
            )

        # Ensure that remaining space is enough for the partition which choose it (if any)
        if dynamic_partition:
            remaining_space = available_bytes - requested_bytes
            min_partition_size = _MIN_SIZE_MAP[dynamic_partition]

            if remaining_space < min_partition_size:
                raise ValueError(
                    f"Minimum size for partition '{dynamic_partition}' "
                    f"is {_format_bytes(min_partition_size)} "
                    f"and there's only {_format_bytes(remaining_space)} left in '{self.disk}'"
                )

        return self

    @model_validator(mode="after")
    def validate_volume_groups(self, info: ValidationInfo) -> DiskConfig:
        """
        Check that the install can wipe the target disk's volume groups and create its own without touching other disks.

        In every layout, no volume group may span the target disk and another one. A volume group only on the target
        disk is fine: the install wipes it. In the LVM layout, no other disk may hold a volume group with the name of
        the one to create.

        Skipped when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            ValueError: If a volume group spans the target disk and another one, or, in the LVM layout, if a volume
                group with the configured name has a physical volume on another disk.
        """
        if _is_schema_only(info):
            return self

        volume_groups = list_volume_groups()

        # Wiping the target disk would take away part of a volume group's physical volumes, destroying the volume group
        # and the data it keeps on the other disks
        for vg, devices in volume_groups.items():
            other_disks = devices - {self.disk}
            if self.disk in devices and other_disks:
                raise ValueError(
                    f"Volume group '{vg}' spans '{self.disk}' and {', '.join(sorted(other_disks))}: "
                    "installing would destroy it; move it off the disk or choose another one"
                )

        # Two volume groups with the same name can't be active at once
        if self.layout == PartitionLayoutEnum.LVM:
            vg_name = self.lvm_config.vg_name
            other_disks = volume_groups.get(vg_name, set()) - {self.disk}

            if other_disks:
                raise ValueError(
                    f"A volume group named '{vg_name}' already exists on {', '.join(sorted(other_disks))}: choose "
                    "another `lvm_config.vg_name`"
                )

        return self


class WifiConfig(_StrictModel):
    """
    Wi-Fi network credentials.
    """

    enabled: bool = _DEFAULT_WIFI_ENABLED
    ssid: WiFiSSID | None = None
    passphrase_env_var: str = _DEFAULT_PSK_PASSPHRASE_ENV_VAR

    @model_validator(mode="after")
    def validate_ssid_is_declared(self) -> WifiConfig:
        """
        Ensure that `ssid` has a value if `enabled` is True.

        Raises:
            ValueError: If wifi.enabled is True but no ssid is set.
        """
        if self.enabled and not self.ssid:
            raise ValueError("You must set an SSID to enable WiFi")
        return self

    @model_validator(mode="after")
    def check_envvar_exists(self, info: ValidationInfo) -> WifiConfig:
        """
        Ensure that `passphrase_env_var` is set when WiFi is enabled.

        Skipped when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            ValueError: If WiFi is enabled but the environment variable is unset or empty.
        """
        if self.enabled and not _is_schema_only(info):
            _require_env_var(self.passphrase_env_var, "WiFi")
        return self

    @model_validator(mode="after")
    def validate_wifi_interface_exists(self, info: ValidationInfo) -> WifiConfig:
        """
        Check that a wireless interface is available if WiFi is configured.

        Raises:
            ValueError: If wifi.enabled but no wireless interface was found.
        """
        if _is_schema_only(info):
            return self

        if self.enabled and wifi_interface() is None:
            raise ValueError("WiFi is configured but no wireless interface was detected on this system.")
        return self


class NetworkConfig(_StrictModel):
    """
    Hostname, domain, interface naming, and optional Wi-Fi.
    """

    hostname: Hostname = _DEFAULT_HOSTNAME
    domain: Domain | None = None
    default_if_names: bool = _DEFAULT_IF_NAMES
    wifi: WifiConfig = Field(default_factory=WifiConfig)


class UserConfig(_StrictModel):
    """User account settings."""

    name: Username
    password: PasswordHash
    root_password: PasswordHash | None = None
    shell: Shell = _DEFAULT_SHELL


class SystemConfig(_StrictModel):
    """
    User account, password, and locale settings.
    """

    user: UserConfig
    locale: str = _DEFAULT_LOCALE
    time_region: str = _DEFAULT_TIME_REGION
    keymap: str = _DEFAULT_KEYMAP

    @model_validator(mode="after")
    def validate_semantic(self, info: ValidationInfo) -> SystemConfig:
        """
        Check `locale`, `time_region`, and `keymap` are all available on this system.

        Skipped entirely when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            ValueError: If any of locale, time_region, or keymap is not available.
        """
        if _is_schema_only(info):
            return self

        if not locale_exists(self.locale):
            raise ValueError(f"Locale '{self.locale}' is not available on this system")
        if not timezone_exists(self.time_region):
            raise ValueError(f"Time region '{self.time_region}' does not exist")
        if not keymap_exists(self.keymap):
            raise ValueError(f"Keymap '{self.keymap}' is not available")

        return self


class SSHConfig(_StrictModel):
    """
    SSH access settings.
    """

    enabled: bool = _DEFAULT_SSH_ENABLED
    ssh_key: SSHPublicKey | None = None
    ssh_port: int = Field(default=_DEFAULT_SSH_PORT, ge=1, le=65535)
    permit_root_login: SSHPermitRootLogin = _DEFAULT_SSH_PERMIT_ROOT_LOGIN

    @model_validator(mode="after")
    def check_enabled_requires_key(self) -> SSHConfig:
        """
        Ensure SSH is not enabled without a key to authorize.

        Raises:
            ValueError: If ssh.enabled is True but no ssh_key is set.
        """
        if self.enabled and not self.ssh_key:
            raise ValueError(
                "security.ssh.enabled is true but no ssh_key was provided - "
                "SSH would be enabled with no way to authenticate"
            )
        return self

    @field_validator("permit_root_login", mode="before")
    @classmethod
    def coerce_bool_permit_root_login(cls, value: Any) -> object:
        """Parse boolean into 'yes' or 'no' as expected by `PermitRootLogin` keyword in sshd_config."""
        if isinstance(value, bool):
            return SSHPermitRootLoginEnum.YES if value else SSHPermitRootLoginEnum.NO
        return value


class SecurityConfig(_StrictModel):
    """SSH settings. Defaults are secure-by-default."""

    ssh: SSHConfig = Field(default_factory=SSHConfig)


class VideoDrivers(_StrictModel):
    """
    Manual driver override.

    Hardware (GPU) drivers are autodetected, but maybe overrriden by user.
    """

    mode: DriversMode = _DEFAULT_DRIVERS_MODE
    packages: list[PackageName] | None = None

    @model_validator(mode="after")
    def validate_manual_requires_packages(self) -> VideoDrivers:
        if self.mode == DriversModeEnum.MANUAL and not self.packages:
            raise ValueError(
                "packages.video_drivers.mode is 'manual' but no packages were provided - "
                "set packages.video_drivers.packages to a list of driver package names."
            )
        return self

    @model_validator(mode="after")
    def validate_manual_packages_exist(self, info: ValidationInfo) -> VideoDrivers:
        """
        Ensure manual driver packages resolve in the official repositories (they are ignored in other modes).

        Skipped when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            ValueError: If the sync databases are missing, pacman can't be queried, or a name doesn't resolve.
        """
        if self.mode == DriversModeEnum.MANUAL and self.packages and not _is_schema_only(info):
            _require_packages_exist(self.packages)
        return self

    @model_validator(mode="after")
    def validate_auto_drivers(self, info: ValidationInfo) -> VideoDrivers:
        if _is_schema_only(info):
            return self

        # If not auto mode, skip
        if self.mode != DriversModeEnum.AUTO:
            return self

        gpus = detect_gpus()

        if not gpus:
            raise ValueError(
                "No GPU detected (or unrecognized). If this is unexpected, set `packages.video_drivers.mode` to "
                "'manual' and list the packages. To skip driver installation, set `packages.video_drivers.mode` to "
                "'none'."
            )

        for vendor, chip in gpus:
            chip_prefix = chip[:2] if chip else ""  # Extract the two first letter of the chip
            if vendor == "nvidia" and is_legacy_nvidia_gpu(chip_prefix):
                raise ValueError(
                    f"Legacy NVIDIA GPU detected ({chip}) - automatic driver selection is not supported. "
                    "Set `packages.video_drivers.mode` to 'manual'. See: https://wiki.archlinux.org/title/NVIDIA. "
                    "If want to skip drivers installation, set `packages.video_drivers.mode` to 'none'."
                )

        return self


class PackagesConfig(_StrictModel):
    """
    Video drivers, the AUR helper and extra packages.
    """

    video_drivers: VideoDrivers = Field(default_factory=VideoDrivers)
    install_paru: bool = _DEFAULT_INSTALL_PARU
    extra: ExtraPackages = Field(default_factory=list)

    @field_validator("extra")
    @classmethod
    def validate_extra_packages_exist(cls, value: list[str], info: ValidationInfo) -> list[str]:
        """
        Ensure every name in `extra` resolves in the official repositories.

        Checked up front so a typo fails validation instead of the install, after the disks were already wiped.
        Skipped when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            ValueError: If the sync databases are missing, pacman can't be queried, or a name doesn't resolve.
        """
        if value and not _is_schema_only(info):
            _require_packages_exist(value)
        return value


class DesktopConfig(_StrictModel):
    """
    The graphical environment.
    """

    environment: DesktopEnv = _DEFAULT_DESKTOP_ENV


class MachineConfig(_StrictModel):
    """
    Machine-local config (`/etc/keystone/machine.yml`, ADR-0008): the repo, ref and host this machine follows.

    Written by `install` on the target and editable by hand; later commands read it, so the repo and `--host` are
    never repeated on the CLI. It holds no secrets.
    """

    repo: str = Field(min_length=1)
    """
    The repo to follow: the `https://` URL given to `install`, as given, or for a local repo the working copy
    `install` cloned it to on this machine (ADR-0009). Any URL or local path, when edited by hand.
    """

    ref: str = Field(min_length=1)
    """The branch, tag or commit used for `install` or `apply`."""

    host: str = Field(min_length=1)
    """The host to `install` or `apply`: a directory under `hosts/` in the repo."""

    def render(self) -> str:
        """
        Return the contents of `machine.yml`: a header comment, then the fields in declaration order.

        `yaml.safe_dump` quotes any value that would load as another type (e.g. a commit like `1234567`), so the
        file always loads back into this model.
        """
        return _MACHINE_FILE_HEADER + yaml.safe_dump(self.model_dump(), sort_keys=False)


class RepoManifest(_StrictModel):
    """
    Repo manifest (`<repo>/keystone.yml`): the config schema the repo is written in and the keystone versions it
    requires.

    Validates the format only. Whether this keystone can use the repo is checked by `check_manifest`.
    """

    schema_version: int
    keystone: str

    @field_validator("keystone")
    @classmethod
    def validate_keystone_specifier_set(cls, value: str) -> str:
        """Validate that `keystone` is a non-empty PEP 440 version specifier, e.g. '>=0.3,<0.4'."""
        err_msg = f"'{value}' is not a valid version specifier (PEP 440), e.g. '>=0.3,<0.4' or '==0.3.2'"

        try:
            specifier = SpecifierSet(value)
        except InvalidSpecifier:
            raise ValueError(err_msg) from None

        # `packaging` parses an empty string as a specifier that matches every version, i.e. no requirement at all
        if not specifier:
            raise ValueError(err_msg)

        return value


class InstallSpec(_StrictModel):
    """
    Root model of `hosts/<host>/install.yml`: what can only be applied by installing the system (ADR-0003).

    A setting belongs here when keystone can't converge it on a running system, e.g. disk layout or encryption.
    `apply` refuses to run if this spec differs from the one recorded at install time.
    """

    disks: DiskConfig


class SystemSpec(_StrictModel):
    """
    Root model of `hosts/<host>/system.yml`: what `apply` converges on every run.
    """

    network: NetworkConfig = Field(default_factory=NetworkConfig)
    system: SystemConfig
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    packages: PackagesConfig = Field(default_factory=PackagesConfig)
    desktop: DesktopConfig = Field(default_factory=DesktopConfig)


# ----------------------
# Config file handling functions
# ----------------------


def check_manifest(manifest: RepoManifest) -> None:
    """
    Check that this keystone version can use a repo, given its manifest.

    The keystone version is checked first: when keystone is outdated, updating it is the useful advice, not the
    unknown schema that comes with it.

    Args:
        manifest (RepoManifest): The validated repo manifest.

    Raises:
        IncompatibleKeystoneVersion: If the installed keystone version is outside `manifest.keystone`.
        UnsupportedSchemaVersion: If this keystone version can't read `manifest.schema_version`.
    """
    if Version(__version__) not in SpecifierSet(manifest.keystone):
        raise IncompatibleKeystoneVersion(
            f"The repo requires keystone '{manifest.keystone}', but {__version__} is installed: "
            "install a matching version or update the 'keystone' requirement in keystone.yml"
        )

    if manifest.schema_version not in _SUPPORTED_SCHEMA_VERSIONS:
        supported = ", ".join(str(version) for version in sorted(_SUPPORTED_SCHEMA_VERSIONS))
        hint = (
            "update keystone"
            if manifest.schema_version > max(_SUPPORTED_SCHEMA_VERSIONS)
            else "migrate the repo to a supported schema"
        )
        raise UnsupportedSchemaVersion(
            f"The repo uses config schema {manifest.schema_version}, but keystone {__version__} "
            f"only reads schema {supported}: {hint}"
        )


def load_spec_file[M: BaseModel](config_file: Path, model: type[M], schema_only: bool = False) -> M:
    """
    Read a YAML config file and validate it against its root model.

    Args:
        config_file (Path): Path of the config file.
        model (type[M]): Root model of the file, e.g. `InstallSpec` for `install.yml`.
        schema_only (bool): Skip semantic validation.

    Returns:
        M: The validated file contents.

    Raises:
        ConfigFileNotFound: If the file does not exist.
        UnreadableConfigFile: If the file exists but cannot be read, e.g. a permissions problem or an I/O error.
        InvalidYAMLConfigFile: If the file is not parseable as YAML, or parses to something other than a mapping.
        ValidationError: If the contents don't validate against `model`.
    """
    try:
        raw = config_file.read_text()
        data = yaml.safe_load(raw)

    except FileNotFoundError as e:
        raise ConfigFileNotFound(f"'{config_file}' does not exist") from e

    except OSError as e:
        raise UnreadableConfigFile(f"Could not read '{config_file}': {e}") from e

    except yaml.YAMLError as e:
        raise InvalidYAMLConfigFile(f"File '{config_file}' is not valid YAML: {e}") from e

    if data is None:
        raise InvalidYAMLConfigFile(f"File '{config_file}' is empty")

    if not isinstance(data, dict):
        raise InvalidYAMLConfigFile(f"File '{config_file}' must contain a YAML mapping, found {type(data).__name__}")

    return model.model_validate(data, context={"schema_only": schema_only})


def _list_hosts(repo: Path) -> list[str]:
    """
    Return the hosts of a config repo: the directories under `hosts/`, sorted. Empty if `hosts/` doesn't exist.
    """
    hosts_dir = repo / HOSTS_DIR
    if not hosts_dir.is_dir():
        return []
    return sorted(path.name for path in hosts_dir.iterdir() if path.is_dir())


def load_host_config(repo: Path, host: str, schema_only: bool = False) -> tuple[InstallSpec, SystemSpec]:
    """
    Load and validate the config of one host from a local config repo (ADR-0002).

    The manifest is checked first: a repo written for another keystone version or config schema can't be validated
    meaningfully. The host must be one of the directories under `hosts/`, which also keeps `host` from pointing
    outside the repo (e.g. `../..`).

    Both host files are validated even if the first one fails, so a single run reports every problem. A file that
    can't be read or parsed still stops at once: there is nothing to validate in it.

    Args:
        repo (Path): Root of the config repo.
        host (str): Name of a directory under `hosts/`.
        schema_only (bool): Skip semantic validation.

    Returns:
        tuple[InstallSpec, SystemSpec]: The validated `install.yml` and `system.yml` of the host.

    Raises:
        InvalidRepo: If `repo` is not a directory or has no `keystone.yml` at its root.
        IncompatibleKeystoneVersion, UnsupportedSchemaVersion: If this keystone can't use the repo.
        HostNotFound: If `host` is not a directory under `hosts/`.
        ConfigFileNotFound: If the host lacks one of its files: the repo doesn't have the expected layout.
        UnreadableConfigFile, InvalidYAMLConfigFile: See `load_spec_file`.
        InvalidConfig: If the manifest, or either host file, doesn't validate. Carries the errors of each file.
    """
    if not repo.is_dir():
        raise InvalidRepo(f"'{repo}' is not a directory")

    manifest_file = repo / MANIFEST_FILE
    if not manifest_file.is_file():
        raise InvalidRepo(f"'{repo}' is not a keystone config repo: there is no {MANIFEST_FILE} at its root")

    errors: dict[str, ValidationError] = {}

    def _load[M: BaseModel](file: str, model: type[M]) -> M | None:
        """Validate one file of the repo, recording its errors instead of raising them."""
        try:
            return load_spec_file(repo / file, model, schema_only)
        except ConfigFileNotFound as e:
            # Within a repo a missing file is a layout problem, not a wrong path given by the user
            raise ConfigFileNotFound(
                f"'{repo}' doesn't have the layout of a config repo: {file} is missing. A config repo needs "
                f"{MANIFEST_FILE}, and {HOSTS_DIR}/<host>/{INSTALL_FILE} and {SYSTEM_FILE} for each host"
            ) from e
        except ValidationError as e:
            errors[file] = e
            return None

    # Unlike the host files below, a bad manifest stops at once: without a known schema, nothing else can be validated
    manifest = _load(MANIFEST_FILE, RepoManifest)
    if manifest is None:
        raise InvalidConfig(errors)
    check_manifest(manifest)

    # Only directories under hosts/ are accepted, which also keeps `host` from escaping the repo (e.g. `../..`)
    hosts = _list_hosts(repo)
    if host not in hosts:
        available = ", ".join(hosts) if hosts else "none"
        raise HostNotFound(f"Host '{host}' not found in '{repo / HOSTS_DIR}'. Available hosts: {available}")

    host_dir = f"{HOSTS_DIR}/{host}"
    install = _load(f"{host_dir}/{INSTALL_FILE}", InstallSpec)
    system = _load(f"{host_dir}/{SYSTEM_FILE}", SystemSpec)
    if install is None or system is None:
        raise InvalidConfig(errors)
    return install, system
