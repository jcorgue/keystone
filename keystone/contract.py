"""
Pydantic models defining the config contract of a keystone repo.

Each file of the repo has its root model: `RepoManifest` (`keystone.yml`), `InstallSpec` (`hosts/<host>/install.yml`)
and `SystemSpec` (`hosts/<host>/system.yml`).
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, LiteralString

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
from pydantic_core import PydanticCustomError

from .__version__ import __version__
from .exceptions import (
    CheckSkipped,
    ConfigFileNotFound,
    ConfigFileNotMapping,
    EmptyConfigFile,
    HostNotFound,
    IgnoredDriverPackages,
    IgnoredRootSSHKey,
    IncompatibleKeystoneVersion,
    InvalidConfig,
    MalformedYAMLConfigFile,
    ProbeFailed,
    RepoFileMissing,
    RepoNotADirectory,
    RepoWithoutManifest,
    UnableToHibernate,
    UnreadableConfigFile,
    UnstableDiskName,
    UnsupportedSchemaVersion,
)
from .probe import (
    STABLE_DISK_LINK_DIRS,
    detect_gpus,
    disk_exists,
    disk_kernel_path,
    disk_stable_path,
    disk_usable_space,
    env_var,
    is_legacy_nvidia_gpu,
    keymap_exists,
    list_volume_groups,
    locale_exists,
    packages_not_found,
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
_SSID_MAX_BYTES = 32  # IEEE 802.11: an SSID is 1 to 32 bytes, of any value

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

_CONTROL_CHARACTER_PATTERN = re.compile(r"[\x00-\x1f\x7f]")
"""ASCII control characters: a newline, a tab… A line of a NetworkManager key file can't hold them as they are."""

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
    """
    Eligible options for the `PermitRootLogin` sshd config keyword. Password authentication is always off, so `yes`
    would let root in exactly like `prohibit-password` does: it isn't offered.
    """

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

    # Only validated sizes reach here (`PartitionsConfig` checks the pattern): a mismatch is a bug in the caller, not a
    # user error, so it raises a plain ValueError rather than a validation error or a KeystoneException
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


def _pattern_validator(
    pattern: re.Pattern[str], error_type: LiteralString, err_msg: LiteralString
) -> Callable[[str], str]:
    """
    Build a validator function that enforces a regex pattern.

    Args:
        pattern: Compiled regex the value must fully match.
        error_type: The error's `type`, e.g. `invalid_hostname`.
        err_msg: Error message raised when the value does not match. May include a `{value}` placeholder, filled in
            with the offending value, which then goes in the error's context. Without it, the value stays out of the
            context: a password or a private key must not be repeated.

    Returns:
        A callable suitable for `Annotated[str, AfterValidator(...)]`.
    """

    def _validate(value: str) -> str:
        if not pattern.match(value):
            raise PydanticCustomError(error_type, err_msg, {"value": value} if "{value}" in err_msg else None)
        return value

    return _validate


def _validate_wifi_ssid(value: str) -> str:
    """
    Ensure an SSID fits IEEE 802.11 and a NetworkManager key file.

    The limit is in bytes, not characters: an SSID with accents or emoji is UTF-8 and takes more bytes than it has
    characters. Any other character is fine: the profile stores the SSID's bytes, and its file name is escaped
    (https://github.com/jcorgue/keystone/issues/132).

    Raises:
        PydanticCustomError: `invalid_ssid_size`, if it is empty or longer than 32 bytes once encoded as UTF-8;
            `invalid_ssid_character`, if it holds a control character.
    """
    size = len(value.encode())
    if not 1 <= size <= _SSID_MAX_BYTES:
        raise PydanticCustomError(
            "invalid_ssid_size",
            "An SSID has 1 to {maximum} bytes in UTF-8, '{value}' has {size}",
            {"value": value, "size": size, "maximum": _SSID_MAX_BYTES},
        )
    if _CONTROL_CHARACTER_PATTERN.search(value):
        raise PydanticCustomError(
            "invalid_ssid_character",
            "The SSID '{value}' holds a control character (a newline, a tab…), which keystone can't write",
            {"value": value},
        )
    return value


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


def _size_validator(pattern: re.Pattern[str], min_size_bytes: int, err_msg: LiteralString) -> Callable[[str], str]:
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
            raise PydanticCustomError("invalid_size", err_msg, {"value": value})

        # Parsed without extra validation - the pattern already guarantees expected input
        size_bytes = convert_size_to_bytes(value)

        if size_bytes < min_size_bytes:
            raise PydanticCustomError(
                "size_below_minimum",
                "'{value}' is below the minimum size of {minimum} for this field",
                {"value": value, "minimum": _format_bytes(min_size_bytes)},
            )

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


def _is_warn_unchecked(info: ValidationInfo) -> bool:
    """
    Return whether a check that can't run on this machine (a `ProbeFailed`) warns and is skipped instead of failing.

    `validate` asks for it: it reports what it couldn't check and goes on. `install` doesn't: it must not touch the disk
    without every check.
    """
    if info.context is None:
        return False
    return bool(info.context.get("warn_unchecked", False))


def _skip_check(error: ProbeFailed, info: ValidationInfo) -> None:
    """
    Handle a check this machine can't run: warn that it was skipped if validation asks for it, raise otherwise.

    Callers return right after it, so the rest of the check doesn't run on what the probe couldn't tell.

    Args:
        error: The probe's failure.
        info: The validation info, whose context says whether to warn (see `_is_warn_unchecked`).

    Raises:
        ProbeFailed: `error`, unless validation warns about the checks it skips.
    """
    if not _is_warn_unchecked(info):
        raise error
    warnings.warn(CheckSkipped(error), stacklevel=1)


def _require_env_var(name: str, feature: str) -> None:
    """
    Ensure that a secret environment variable is set and non-empty.

    Environment variables are live-system state: callers must skip this under `schema_only`.

    Args:
        name: Name of the environment variable.
        feature: Human-readable feature that needs it, used in the error message.

    Raises:
        PydanticCustomError: `env_var_unset`, if the variable is unset or empty.
    """
    if env_var(name) is None:
        raise PydanticCustomError(
            "env_var_unset",
            "You must set the environment variable '{name}' to enable {feature}. "
            "E.g: `{name}=<secret> keystone install`",
            {"name": name, "feature": feature},
        )


def _require_packages_exist(names: list[str], info: ValidationInfo) -> None:
    """
    Ensure every name resolves in the official repositories (packages, groups or providers).

    Checked during validation so a typo fails before the install wipes any disk. Querying pacman is live-system
    state: callers must skip this under `schema_only`.

    Args:
        names: Package names as written in the config.
        info: The validation info, for `_skip_check`.

    Raises:
        PydanticCustomError: `packages_not_found`.
        ProbeFailed: If pacman can't be queried or its sync databases are missing, unless validation warns about the
            checks it skips.
    """
    try:
        missing = packages_not_found(names)
    except ProbeFailed as e:
        _skip_check(e, info)
        return

    if missing:
        raise PydanticCustomError(
            "packages_not_found",
            "Not found in the official repositories: {packages}",
            {"packages": ", ".join(missing)},
        )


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
            error_type="invalid_lvm_name",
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
            error_type="invalid_hostname",
            err_msg="'{value}' is not a valid hostname (a single RFC 1123 label: up to 63 alphanumeric "
            "characters or hyphens, no leading/trailing hyphen, no dots; set the domain in `network.domain`)",
        )
    ),
]

Domain = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_DOMAIN_PATTERN, error_type="invalid_domain", err_msg="'{value}' is not a valid domain"
        )
    ),
]

Username = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_USERNAME_PATTERN,
            error_type="invalid_username",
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
            error_type="password_not_hashed",
            err_msg="system.password must be a SHA-512 crypt hash (format: $6$<salt>$<hash>), "
            "never a plaintext password. Generate one with `mkpasswd -m sha-512`",
        )
    ),
]

WiFiSSID = Annotated[str, AfterValidator(_validate_wifi_ssid), Field(description="WiFi network name (SSID)")]

SSHPublicKey = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_SSH_PUBKEY_PATTERN,
            error_type="invalid_ssh_public_key",
            err_msg="An SSH key must be a public key line (e.g. 'ssh-ed25519 AAAA... user@host'), never a private key",
        )
    ),
]

PackageName = Annotated[
    str,
    AfterValidator(
        _pattern_validator(
            pattern=_PACKAGE_NAME_PATTERN,
            error_type="invalid_package_name",
            err_msg="'{value}' is not a valid package name",
        )
    ),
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
            PydanticCustomError: `env_var_unset`, if encryption is enabled but the environment variable is unset or
                empty.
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
            PydanticCustomError: `duplicate_lv_name`, if two or more LV fields share a name.
        """
        fields_by_name: dict[str, list[str]] = {}
        for field, name in self.model_dump(exclude={"vg_name"}).items():
            fields_by_name.setdefault(name, []).append(field)

        for name, fields in fields_by_name.items():
            if len(fields) > 1:
                raise PydanticCustomError(
                    "duplicate_lv_name",
                    "Duplicate LV name '{name}' in {fields}",
                    {"name": name, "fields": ", ".join(fields)},
                )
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
            PydanticCustomError: `several_rest_of_disk`, if more than one partition uses `REST_OF_DISK_KEYWORD`.
        """
        sizes = self.model_dump(exclude_none=True).values()
        if list(sizes).count(REST_OF_DISK_KEYWORD) > 1:
            raise PydanticCustomError(
                "several_rest_of_disk",
                "Only one partition can use the value '{keyword}'",
                {"keyword": REST_OF_DISK_KEYWORD},
            )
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
            PydanticCustomError: `disk_not_found`, `disk_too_small` or `rest_of_disk_too_small`.
        """
        if _is_schema_only(info):
            return self

        try:
            found = disk_exists(self.disk)
        except ProbeFailed as e:
            _skip_check(e, info)
            return self

        if not found:
            raise PydanticCustomError(
                "disk_not_found", "Disk '{disk}' was not found on this machine", {"disk": self.disk}
            )

        is_lvm = self.layout == "lvm"
        requested_bytes = 0
        try:
            available_bytes = disk_usable_space(self.disk, is_encrypted=self.encryption.enabled, is_lvm=is_lvm)
        except ProbeFailed as e:
            _skip_check(e, info)
            return self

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
            raise PydanticCustomError(
                "disk_too_small",
                "Requested partitions total {requested} but '{disk}' only has {available} available",
                {
                    "disk": self.disk,
                    "requested": _format_bytes(requested_bytes),
                    "available": _format_bytes(available_bytes),
                },
            )

        # Ensure that remaining space is enough for the partition which choose it (if any)
        if dynamic_partition:
            remaining_space = available_bytes - requested_bytes
            min_partition_size = _MIN_SIZE_MAP[dynamic_partition]

            if remaining_space < min_partition_size:
                raise PydanticCustomError(
                    "rest_of_disk_too_small",
                    "Minimum size for partition '{partition}' is {minimum} and there's only {left} left in '{disk}'",
                    {
                        "disk": self.disk,
                        "partition": dynamic_partition,
                        "minimum": _format_bytes(min_partition_size),
                        "left": _format_bytes(remaining_space),
                    },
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
            PydanticCustomError: `vg_spans_disks` if a volume group spans the target disk and another one, or, in the
                LVM layout, `vg_name_taken` if a volume group with the configured name has a physical volume on
                another disk.
        """
        if _is_schema_only(info):
            return self
        try:
            volume_groups = list_volume_groups()
        except ProbeFailed as e:
            _skip_check(e, info)
            return self

        disk = disk_kernel_path(self.disk)

        # Wiping the target disk would take away part of a volume group's physical volumes, destroying the volume group
        # and the data it keeps on the other disks
        for vg, devices in volume_groups.items():
            other_disks = devices - {disk}
            if disk in devices and other_disks:
                raise PydanticCustomError(
                    "vg_spans_disks",
                    "Volume group '{vg}' spans '{disk}' and {other_disks}: installing would destroy it; move it off "
                    "the disk or choose another one",
                    {"vg": vg, "disk": self.disk, "other_disks": ", ".join(sorted(other_disks))},
                )

        # Two volume groups with the same name can't be active at once
        if self.layout == PartitionLayoutEnum.LVM:
            vg_name = self.lvm_config.vg_name
            other_disks = volume_groups.get(vg_name, set()) - {disk}

            if other_disks:
                raise PydanticCustomError(
                    "vg_name_taken",
                    "A volume group named '{vg}' already exists on {other_disks}: choose another `lvm_config.vg_name`",
                    {"vg": vg_name, "other_disks": ", ".join(sorted(other_disks))},
                )

        return self

    @model_validator(mode="after")
    def warning_unable_to_hibernate(self) -> DiskConfig:
        """
        Warn that the system can't hibernate with the standard layout, encryption and swap: the initramfs only unlocks
        root's container, so it can't resume from the encrypted swap. Config only, so it runs in schema-only
        validation too.
        """
        if self.layout == PartitionLayoutEnum.STANDARD and self.encryption.enabled and self.partitions.swap:
            warnings.warn(
                UnableToHibernate(),
                stacklevel=1,
            )
        return self

    @model_validator(mode="after")
    def warning_on_unstable_disk_name(self, info: ValidationInfo) -> DiskConfig:
        """
        Warn that a disk given by a name that can change between boots, e.g. `/dev/sda`, may name another disk the next
        time this config is installed, and show the by-id or by-path link of the same disk to use instead (ADR-0012).
        `apply` needs no warning: it identifies the disk by its partition table identifier.

        Nothing to warn about when the disk is already given by a stable link, or when udev made none for it: there is
        no better name to offer. Skipped when schema_only=True (see `_is_schema_only` docstring).
        """
        if _is_schema_only(info) or Path(self.disk).parent in STABLE_DISK_LINK_DIRS:
            return self

        if stable_path := disk_stable_path(self.disk):
            warnings.warn(UnstableDiskName(self.disk, stable_path), stacklevel=1)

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
            PydanticCustomError: `wifi_without_ssid`, if wifi.enabled is True but no ssid is set.
        """
        if self.enabled and not self.ssid:
            raise PydanticCustomError("wifi_without_ssid", "You must set an SSID to enable WiFi")
        return self

    @model_validator(mode="after")
    def check_envvar_exists(self, info: ValidationInfo) -> WifiConfig:
        """
        Ensure that `passphrase_env_var` is set when WiFi is enabled.

        Skipped when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            PydanticCustomError: `env_var_unset`, if WiFi is enabled but the environment variable is unset or empty.
        """
        if self.enabled and not _is_schema_only(info):
            _require_env_var(self.passphrase_env_var, "WiFi")
        return self

    @model_validator(mode="after")
    def validate_wifi_interface_exists(self, info: ValidationInfo) -> WifiConfig:
        """
        Check that a wireless interface is available if WiFi is configured.

        Raises:
            PydanticCustomError: `no_wifi_interface`, if wifi.enabled but no wireless interface was found.
        """
        if _is_schema_only(info):
            return self

        if not self.enabled:
            return self

        try:
            interface = wifi_interface()
        except ProbeFailed as e:
            _skip_check(e, info)
            return self

        if interface is None:
            raise PydanticCustomError(
                "no_wifi_interface", "WiFi is configured but no wireless interface was detected on this system."
            )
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
            PydanticCustomError: `locale_not_found`, `time_region_not_found` or `keymap_not_found`.
        """
        if _is_schema_only(info):
            return self

        if not locale_exists(self.locale):
            raise PydanticCustomError(
                "locale_not_found", "Locale '{locale}' is not available on this system", {"locale": self.locale}
            )
        if not timezone_exists(self.time_region):
            raise PydanticCustomError(
                "time_region_not_found", "Time region '{time_region}' does not exist", {"time_region": self.time_region}
            )
        try:
            keymap_found = keymap_exists(self.keymap)
        except ProbeFailed as e:
            _skip_check(e, info)
            return self

        if not keymap_found:
            raise PydanticCustomError("keymap_not_found", "Keymap '{keymap}' is not available", {"keymap": self.keymap})

        return self


class SSHConfig(_StrictModel):
    """
    SSH access settings.
    """

    enabled: bool = _DEFAULT_SSH_ENABLED
    ssh_key: SSHPublicKey | None = None
    ssh_port: int = Field(default=_DEFAULT_SSH_PORT, ge=1, le=65535)
    permit_root_login: SSHPermitRootLogin = _DEFAULT_SSH_PERMIT_ROOT_LOGIN
    ssh_root_key: SSHPublicKey | None = None

    @model_validator(mode="after")
    def check_enabled_requires_key(self) -> SSHConfig:
        """
        Ensure SSH is not enabled without a key to authorize.

        Raises:
            PydanticCustomError: `ssh_without_key`, if ssh.enabled is True but no ssh_key is set.
        """
        if self.enabled and not self.ssh_key:
            raise PydanticCustomError(
                "ssh_without_key",
                "security.ssh.enabled is true but no ssh_key was provided - SSH would be enabled with no way to "
                "authenticate",
            )
        return self

    @model_validator(mode="after")
    def check_root_login_requires_key(self) -> SSHConfig:
        """
        Ensure root can log in when SSH lets it: with password authentication off, only a key of its own lets root in.

        Raises:
            PydanticCustomError: `ssh_root_without_key`, if SSH is enabled with `permit_root_login: prohibit-password`
                but no `ssh_root_key` is set.
        """
        if (
            self.enabled
            and self.permit_root_login == SSHPermitRootLoginEnum.PROHIBIT_PASSWORD
            and not self.ssh_root_key
        ):
            raise PydanticCustomError(
                "ssh_root_without_key",
                "security.ssh.permit_root_login is 'prohibit-password' but no ssh_root_key was provided - root could "
                "never log in",
            )
        return self

    @model_validator(mode="after")
    def warning_root_key_without_root_login(self) -> SSHConfig:
        """
        Warn that `ssh_root_key` is ignored when root can't log in over SSH. Config only, so it runs in schema-only
        validation too.
        """
        if self.ssh_root_key and self.permit_root_login == SSHPermitRootLoginEnum.NO:
            warnings.warn(IgnoredRootSSHKey(), stacklevel=1)
        return self

    @field_validator("permit_root_login", mode="before")
    @classmethod
    def coerce_false_permit_root_login(cls, value: Any) -> object:
        """
        Read `false` as 'no': YAML 1.1 parses an unquoted `no` as a boolean. `true` stays a boolean and is rejected,
        as there is no `yes`.
        """
        if value is False:
            return SSHPermitRootLoginEnum.NO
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
            raise PydanticCustomError(
                "manual_drivers_without_packages",
                "packages.video_drivers.mode is 'manual' but no packages were provided - set "
                "packages.video_drivers.packages to a list of driver package names.",
            )
        return self

    @model_validator(mode="after")
    def validate_manual_packages_exist(self, info: ValidationInfo) -> VideoDrivers:
        """
        Ensure manual driver packages resolve in the official repositories (they are ignored in other modes).

        Skipped when schema_only=True (see `_is_schema_only` docstring).

        Raises:
            PydanticCustomError: See `_require_packages_exist`.
        """
        if self.mode == DriversModeEnum.MANUAL and self.packages and not _is_schema_only(info):
            _require_packages_exist(self.packages, info)
        return self

    @model_validator(mode="after")
    def validate_auto_drivers(self, info: ValidationInfo) -> VideoDrivers:
        if _is_schema_only(info):
            return self

        # If not auto mode, skip
        if self.mode != DriversModeEnum.AUTO:
            return self

        try:
            gpus = detect_gpus()
        except ProbeFailed as e:
            _skip_check(e, info)
            return self

        if not gpus:
            raise PydanticCustomError(
                "no_gpu_detected",
                "No GPU detected (or unrecognized). If this is unexpected, set `packages.video_drivers.mode` to "
                "'manual' and list the packages. To skip driver installation, set `packages.video_drivers.mode` to "
                "'none'.",
            )

        for vendor, chip in gpus:
            chip_prefix = chip[:2] if chip else ""  # Extract the two first letter of the chip
            if vendor == "nvidia" and is_legacy_nvidia_gpu(chip_prefix):
                raise PydanticCustomError(
                    "legacy_nvidia_gpu",
                    "Legacy NVIDIA GPU detected ({chip}) - automatic driver selection is not supported. "
                    "Set `packages.video_drivers.mode` to 'manual'. See: https://wiki.archlinux.org/title/NVIDIA. "
                    "If want to skip drivers installation, set `packages.video_drivers.mode` to 'none'.",
                    {"chip": chip},
                )

        return self

    @model_validator(mode="after")
    def warning_not_manual_when_packages_selected(self) -> VideoDrivers:
        """
        Warn that `packages` is ignored when `mode` isn't `manual`. Config only, so it runs in schema-only validation
        too.
        """
        if self.packages and self.mode != DriversModeEnum.MANUAL:
            warnings.warn(
                IgnoredDriverPackages(self.mode, self.packages),
                stacklevel=1,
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
            PydanticCustomError: See `_require_packages_exist`.
        """
        if value and not _is_schema_only(info):
            _require_packages_exist(value, info)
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
        error = PydanticCustomError(
            "invalid_version_specifier",
            "'{value}' is not a valid version specifier (PEP 440), e.g. '>=0.3,<0.4' or '==0.3.2'",
            {"value": value},
        )

        try:
            specifier = SpecifierSet(value)
        except InvalidSpecifier:
            raise error from None

        # `packaging` parses an empty string as a specifier that matches every version, i.e. no requirement at all
        if not specifier:
            raise error

        return value


class InstallSpec(_StrictModel):
    """
    Root model of `hosts/<host>/install.yml`: what can only be applied by installing the system (ADR-0003).

    A setting belongs here when keystone can't converge it on a running system, e.g. disk layout or encryption.
    `apply` refuses to run if this spec differs from the one recorded at install time.
    """

    disks: DiskConfig

    def snapshot(self) -> dict[str, Any]:
        """
        The install config as `install` records it in the state and `apply` compares it (ADR-0003, ADR-0011).

        Normalized, defaults included, so a field left out and the same field set to its default compare equal; plain
        JSON data, so it is stored and compared without validating it back. Left out is what doesn't shape the
        installed system, so that changing it is not refused as an install-time change:
        - `disks.disk`: the installed disk is identified by its partition table identifier instead, so naming it by
          another path is not a change (ADR-0012);
        - `disks.encryption.passphrase_env_var`: only `install` reads the passphrase;
        - `disks.lvm_config` outside the LVM layout, which creates no volume group.

        Returns:
            The spec as JSON data, without those fields.
        """
        disks_exclude: dict[str, Any] = {"disk": True, "encryption": {"passphrase_env_var": True}}
        if self.disks.layout != PartitionLayoutEnum.LVM:
            disks_exclude["lvm_config"] = True
        return self.model_dump(mode="json", exclude={"disks": disks_exclude})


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
        raise IncompatibleKeystoneVersion(manifest.keystone, __version__)

    if manifest.schema_version not in _SUPPORTED_SCHEMA_VERSIONS:
        raise UnsupportedSchemaVersion(manifest.schema_version, list(_SUPPORTED_SCHEMA_VERSIONS), __version__)


def load_spec_file[M: BaseModel](
    config_file: Path, model: type[M], schema_only: bool = False, warn_unchecked: bool = False
) -> M:
    """
    Read a YAML config file and validate it against its root model.

    Args:
        config_file (Path): Path of the config file.
        model (type[M]): Root model of the file, e.g. `InstallSpec` for `install.yml`.
        schema_only (bool): Skip semantic validation.
        warn_unchecked (bool): Warn about and skip the checks this machine can't run (e.g. listing volume groups without
            root), instead of failing.

    Returns:
        M: The validated file contents.

    Raises:
        ConfigFileNotFound: If the file does not exist.
        UnreadableConfigFile: If the file exists but cannot be read, e.g. a permissions problem or an I/O error.
        MalformedYAMLConfigFile: If the file is not parseable as YAML.
        EmptyConfigFile: If the file holds nothing.
        ConfigFileNotMapping: If the file parses to something other than a mapping.
        ValidationError: If the contents don't validate against `model`.
    """
    try:
        raw = config_file.read_text()
        data = yaml.safe_load(raw)

    except FileNotFoundError as e:
        raise ConfigFileNotFound(config_file) from e

    except OSError as e:
        raise UnreadableConfigFile(config_file, e.strerror or str(e)) from e

    except yaml.YAMLError as e:
        raise MalformedYAMLConfigFile(config_file, str(e)) from e

    if data is None:
        raise EmptyConfigFile(config_file)

    if not isinstance(data, dict):
        raise ConfigFileNotMapping(config_file, type(data).__name__)

    return model.model_validate(data, context={"schema_only": schema_only, "warn_unchecked": warn_unchecked})


def _list_hosts(repo: Path) -> list[str]:
    """
    Return the hosts of a config repo: the directories under `hosts/`, sorted. Empty if `hosts/` doesn't exist.
    """
    hosts_dir = repo / HOSTS_DIR
    if not hosts_dir.is_dir():
        return []
    return sorted(path.name for path in hosts_dir.iterdir() if path.is_dir())


def load_host_config(
    repo: Path, host: str, schema_only: bool = False, warn_unchecked: bool = False
) -> tuple[InstallSpec, SystemSpec]:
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
        warn_unchecked (bool): Warn about and skip the checks this machine can't run (e.g. listing volume groups without
            root), instead of failing.

    Returns:
        tuple[InstallSpec, SystemSpec]: The validated `install.yml` and `system.yml` of the host.

    Raises:
        RepoNotADirectory: If `repo` is not a directory.
        RepoWithoutManifest: If `repo` has no `keystone.yml` at its root.
        IncompatibleKeystoneVersion, UnsupportedSchemaVersion: If this keystone can't use the repo.
        HostNotFound: If `host` is not a directory under `hosts/`.
        RepoFileMissing: If the host lacks one of its files: the repo doesn't have the expected layout.
        UnreadableConfigFile, InvalidYAMLConfigFile: See `load_spec_file`.
        InvalidConfig: If the manifest, or either host file, doesn't validate. Carries the errors of each file.
    """
    if not repo.is_dir():
        raise RepoNotADirectory(repo)

    manifest_file = repo / MANIFEST_FILE
    if not manifest_file.is_file():
        raise RepoWithoutManifest(repo)

    errors: dict[str, ValidationError] = {}

    def _load[M: BaseModel](file: str, model: type[M]) -> M | None:
        """Validate one file of the repo, recording its errors instead of raising them."""
        try:
            return load_spec_file(repo / file, model, schema_only, warn_unchecked)
        except ConfigFileNotFound as e:
            # Within a repo a missing file is a layout problem, not a wrong path given by the user
            raise RepoFileMissing(repo, file) from e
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
        raise HostNotFound(host, repo / HOSTS_DIR, hosts)

    host_dir = f"{HOSTS_DIR}/{host}"
    install = _load(f"{host_dir}/{INSTALL_FILE}", InstallSpec)
    system = _load(f"{host_dir}/{SYSTEM_FILE}", SystemSpec)
    if install is None or system is None:
        raise InvalidConfig(errors)
    return install, system
