"""
Suite of tests for the reusable `Annotated` types and helper functions in `contract`.
"""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import TypeAdapter, ValidationError, ValidationInfo

from keystone import contract
from keystone.contract import (
    REST_OF_DISK_KEYWORD,
    DesktopEnv,
    DesktopEnvEnum,
    Domain,
    DriversMode,
    DriversModeEnum,
    ExtraPackages,
    Hostname,
    HttpsUrl,
    LVMName,
    PackageName,
    PartitionLayout,
    PartitionLayoutEnum,
    PasswordHash,
    Shell,
    ShellEnum,
    SizeBoot,
    SizeHome,
    SizeRoot,
    SizeSwap,
    SizeVar,
    SSHPermitRootLogin,
    SSHPermitRootLoginEnum,
    SSHPublicKey,
    Username,
    WiFiSSID,
    convert_size_to_bytes,
)
from tests.fixtures import GIB, MIB, PASSWORD_HASH, SSH_KEY

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def validate():
    """
    Validate a value against an `Annotated` type, returning the validated value.
    """

    def _validate(annotated_type: Any, value: Any) -> Any:
        return TypeAdapter(annotated_type).validate_python(value)

    return _validate


# ----------------------
# Tests - size helpers
# ----------------------


@pytest.mark.parametrize(
    "size, expected",
    [
        (None, 0),
        ("512 MiB", 512 * MIB),
        ("40 GiB", 40 * GIB),
        ("1 mib", MIB),
        ("2 GIB", 2 * GIB),
        ("0 MiB", 0),
        ("10   GiB", 10 * GIB),
    ],
)
def test_convert_size_to_bytes(size, expected):
    """
    Test that sizes convert to bytes with a case-insensitive unit, and None means 0.
    """
    assert convert_size_to_bytes(size) == expected


@pytest.mark.parametrize("size", ["512", "512MiB", "512 MB", "1.5 GiB", "-1 GiB", "GiB", "", REST_OF_DISK_KEYWORD])
def test_convert_size_to_bytes_invalid(size):
    """
    Test that anything outside the "<integer> MiB|GiB" format raises a ValueError.
    """
    with pytest.raises(ValueError, match="does not match the expected size format"):
        convert_size_to_bytes(size)


@pytest.mark.parametrize(
    "size_bytes, expected",
    [
        (512 * MIB, "512 MiB"),
        (GIB, "1 GiB"),
        (40 * GIB, "40 GiB"),
        (GIB + 512 * MIB, "1.5 GiB"),
        (49664 * MIB, "48.5 GiB"),
        (10 * GIB + 50 * MIB, "10.04 GiB"),  # Keeps a leading zero in the decimals
        (40 * GIB - 1, "39.99 GiB"),  # Truncated: never rounded up to 40 GiB
        (1023 * MIB, "1023 MiB"),  # Below 1 GiB
        (MIB + 1, "1 MiB"),  # Truncated to whole MiB
        (0, "0 MiB"),
    ],
)
def test_format_bytes(size_bytes, expected):
    """
    Test that byte counts render in GiB with at most two decimals from 1 GiB up, else in whole MiB, truncated.
    """
    assert contract._format_bytes(size_bytes) == expected


# ----------------------
# Tests - size types
# ----------------------


@pytest.mark.parametrize(
    "size_type, minimum, below",
    [
        (SizeBoot, "512 MiB", "511 MiB"),
        (SizeRoot, "10 GiB", "10239 MiB"),
        (SizeSwap, "512 MiB", "511 MiB"),
        (SizeHome, "1 GiB", "1023 MiB"),
        (SizeVar, "2 GiB", "2047 MiB"),
    ],
)
def test_size_types_minimum(validate, size_type, minimum, below):
    """
    Test that each partition size accepts exactly its minimum and rejects anything below it.
    """
    assert validate(size_type, minimum) == minimum

    with pytest.raises(ValidationError, match="below the minimum size"):
        validate(size_type, below)


@pytest.mark.parametrize("size_type", [SizeBoot, SizeRoot, SizeSwap, SizeHome, SizeVar])
def test_size_types_accept_rest_of_disk(validate, size_type):
    """
    Test that every size accepts "100%FREE": its minimum is checked later, once the remainder is known.
    """
    assert validate(size_type, REST_OF_DISK_KEYWORD) == REST_OF_DISK_KEYWORD


@pytest.mark.parametrize("value", ["40", "40GiB", "40 GB", "40 TiB", "forty GiB", "100%free", ""])
def test_size_types_reject_bad_format(validate, value):
    """
    Test that sizes outside the "<integer> MiB|GiB" format are rejected with a hint.
    """
    with pytest.raises(ValidationError, match="is not a valid size"):
        validate(SizeRoot, value)


def test_size_types_keep_original_string(validate):
    """
    Test that a valid size is kept as written, not normalized.
    """
    assert validate(SizeRoot, "40 gib") == "40 gib"


# ----------------------
# Tests - pattern types
# ----------------------


@pytest.mark.parametrize(
    "value",
    ["vg0", "lv_root", "a", "vg.main", "vg+1", "_vg", "vg-main", "VG0", ".hidden", "snapshots", "...", "pvmove1"],
)
def test_lvm_name_valid(validate, value):
    """
    Test that names allowed by lvm(8) are accepted, including ones that merely contain a reserved word.
    """
    assert validate(LVMName, value) == value


@pytest.mark.parametrize("value", ["-vg", ".", "..", "snapshot", "pvmove", "vg 0", "vg/0", "vg@0", ""])
def test_lvm_name_invalid(validate, value):
    """
    Test that a leading hyphen, reserved names and illegal characters are rejected.
    """
    with pytest.raises(ValidationError, match="is not a valid LVM name"):
        validate(LVMName, value)


@pytest.mark.parametrize("value", ["keystone", "my-box", "box1", "a", "a" * 63, "1box", "BOX"])
def test_hostname_valid(validate, value):
    """
    Test that single RFC 1123 labels are accepted as hostnames.
    """
    assert validate(Hostname, value) == value


@pytest.mark.parametrize(
    "value",
    ["-box", "box-", "my_box", "my box", "a" * 64, "host.example.com", "box..com", ".box", "box.", ""],
)
def test_hostname_invalid(validate, value):
    """
    Test that hyphens at the edges, illegal characters, dots and labels over 63 chars are rejected.

    A dotted hostname would end up duplicated in /etc/hosts, where keystone appends the domain to build the FQDN.
    """
    with pytest.raises(ValidationError, match="is not a valid hostname"):
        validate(Hostname, value)


@pytest.mark.parametrize(
    "value, valid",
    [
        ("example.com", True),
        ("lan", True),
        ("sub.example.com", True),
        ("-bad.com", False),
        ("bad-.com", False),
        ("a b", False),
        ("box..com", False),
        (".com", False),
        ("com.", False),
        (f"{'a' * 64}.com", False),
    ],
)
def test_domain(validate, value, valid):
    """
    Test that domains are one or more RFC 1123 labels separated by dots.
    """
    if valid:
        assert validate(Domain, value) == value
    else:
        with pytest.raises(ValidationError, match="is not a valid domain"):
            validate(Domain, value)


@pytest.mark.parametrize("value", ["tester", "_svc", "user_1", "user-1", "a", "a" * 32])
def test_username_valid(validate, value):
    """
    Test that POSIX portable usernames are accepted.
    """
    assert validate(Username, value) == value


@pytest.mark.parametrize("value", ["Tester", "1user", "-user", "us er", "user.name", "a" * 33, ""])
def test_username_invalid(validate, value):
    """
    Test that an uppercase or non-letter start, illegal characters and names over 32 chars are rejected.
    """
    with pytest.raises(ValidationError, match="is not a valid username"):
        validate(Username, value)


@pytest.mark.parametrize("value", [PASSWORD_HASH, "$6$s$h", "$6$rounds=5000$salt$hash"])
def test_password_hash_valid(validate, value):
    """
    Test that SHA-512 crypt hashes are accepted.
    """
    assert validate(PasswordHash, value) == value


@pytest.mark.parametrize(
    "value",
    ["hunter2", "$1$salt$md5hash", "$5$salt$sha256hash", "$y$j9T$salt$yescrypt", "$6$salt", "$6$$hash", ""],
)
def test_password_hash_invalid(validate, value):
    """
    Test that plaintext passwords and every non SHA-512 scheme are rejected, pointing to `mkpasswd`.
    """
    with pytest.raises(ValidationError, match="mkpasswd -m sha-512"):
        validate(PasswordHash, value)


@pytest.mark.parametrize("value", ["home", "My Network!", "a", "a" * 32, "free ascii ~"])
def test_wifi_ssid_valid(validate, value):
    """
    Test that printable ASCII SSIDs of 1 to 32 characters are accepted.
    """
    assert validate(WiFiSSID, value) == value


@pytest.mark.parametrize("value", ["", "a" * 33, "café", "tab\there"])
def test_wifi_ssid_invalid(validate, value):
    """
    Test that empty, too long and non-printable-ASCII SSIDs are rejected.
    """
    with pytest.raises(ValidationError):
        validate(WiFiSSID, value)


@pytest.mark.parametrize(
    "value",
    [
        SSH_KEY,
        "ssh-rsa AAAAB3NzaC1yc2E=",
        "ecdsa-sha2-nistp256 AAAAE2VjZHNh",
        "ecdsa-sha2-nistp384 AAAAE2VjZHNh",
        "ecdsa-sha2-nistp521 AAAAE2VjZHNh",
        "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5",  # No comment
    ],
)
def test_ssh_public_key_valid(validate, value):
    """
    Test that public key lines of every supported type are accepted, with or without a comment.
    """
    assert validate(SSHPublicKey, value) == value


@pytest.mark.parametrize(
    "value",
    [
        "-----BEGIN OPENSSH " + "PRIVATE KEY-----",  # Split so the detect-private-key hook ignores it
        "ssh-dss AAAAB3NzaC1kc3M=",
        "ssh-ed25519",
        "AAAAC3NzaC1lZDI1NTE5",
        "ssh-ed25519 !!!notbase64",
        "",
    ],
)
def test_ssh_public_key_invalid(validate, value):
    """
    Test that private keys, unsupported types and malformed lines are rejected.
    """
    with pytest.raises(ValidationError, match="never a private key"):
        validate(SSHPublicKey, value)


@pytest.mark.parametrize("value", ["neovim", "base-devel", "lib32-mesa", "gtk3", "python3.12", "c++utilities", "0ad"])
def test_package_name_valid(validate, value):
    """
    Test that names with pacman's legal characters are accepted.
    """
    assert validate(PackageName, value) == value


@pytest.mark.parametrize("value", ["Neovim", "-neovim", ".hidden", "neo vim", "neovim/git", "neovim>=0.9", ""])
def test_package_name_invalid(validate, value):
    """
    Test that uppercase, a leading symbol, spaces and version constraints are rejected.
    """
    with pytest.raises(ValidationError, match="is not a valid package name"):
        validate(PackageName, value)


@pytest.mark.parametrize("value", ["https://github.com/u/dotfiles", "https://example.com/a.git"])
def test_https_url_valid(validate, value):
    """
    Test that https URLs are accepted.
    """
    assert validate(HttpsUrl, value) == value


@pytest.mark.parametrize(
    "value",
    ["http://github.com/u/d", "git@github.com:u/d.git", "ssh://git@github.com/u/d", "https://", "https://a b", ""],
)
def test_https_url_invalid(validate, value):
    """
    Test that plain http, SSH clone URLs and malformed URLs are rejected.
    """
    with pytest.raises(ValidationError, match="must be an https:// URL"):
        validate(HttpsUrl, value)


# ----------------------
# Tests - enum types
# ----------------------


@pytest.mark.parametrize(
    "enum_type, default",
    [
        (PartitionLayout, PartitionLayoutEnum.STANDARD),
        (Shell, ShellEnum.BASH),
        (DesktopEnv, DesktopEnvEnum.NONE),
        (DriversMode, DriversModeEnum.NONE),
        (SSHPermitRootLogin, SSHPermitRootLoginEnum.NO),
    ],
)
def test_enum_types_default_on_null(validate, enum_type, default):
    """
    Test that an empty YAML value (None) falls back to the default instead of failing.
    """
    assert validate(enum_type, None) == default


@pytest.mark.parametrize(
    "enum_type, value, expected",
    [
        (PartitionLayout, "lvm", PartitionLayoutEnum.LVM),
        (Shell, "zsh", ShellEnum.ZSH),
        (Shell, "fish", ShellEnum.FISH),
        (DesktopEnv, "gnome", DesktopEnvEnum.GNOME),
        (DesktopEnv, "kde", DesktopEnvEnum.KDE),
        (DriversMode, "auto", DriversModeEnum.AUTO),
        (DriversMode, "manual", DriversModeEnum.MANUAL),
        (SSHPermitRootLogin, "prohibit-password", SSHPermitRootLoginEnum.PROHIBIT_PASSWORD),
    ],
)
def test_enum_types_accept_values(validate, enum_type, value, expected):
    """
    Test that every enum accepts its values.
    """
    assert validate(enum_type, value) == expected


@pytest.mark.parametrize(
    "enum_type, value",
    [
        (PartitionLayout, "btrfs"),
        (Shell, "sh"),
        (DesktopEnv, "hyprland"),
        (DriversMode, "nvidia"),
        (SSHPermitRootLogin, "maybe"),
    ],
)
def test_enum_types_reject_unknown(validate, enum_type, value):
    """
    Test that every enum rejects unknown values.
    """
    with pytest.raises(ValidationError):
        validate(enum_type, value)


@pytest.mark.parametrize("value, expected", [(None, []), ([], []), (["neovim", "git"], ["neovim", "git"])])
def test_extra_packages_default_on_null(validate, value, expected):
    """
    Test that an empty `extra:` key means no packages.
    """
    assert validate(ExtraPackages, value) == expected


def test_extra_packages_validate_each_name(validate):
    """
    Test that each name in the list is checked, pointing to the offending element.
    """
    with pytest.raises(ValidationError) as exc_info:
        validate(ExtraPackages, ["neovim", "Bad Name"])

    assert exc_info.value.errors()[0]["loc"] == (1,)


# ----------------------
# Tests - validation helpers
# ----------------------


@pytest.mark.parametrize(
    "context, expected",
    [
        (None, False),
        ({}, False),
        ({"schema_only": False}, False),
        ({"schema_only": True}, True),
    ],
)
def test_is_schema_only(context, expected):
    """
    Test that only `schema_only=True` skips the live-system checks: no context or no key means full validation.
    """
    # `_is_schema_only` only reads `context`, so a stand-in with just that attribute is enough
    info = cast(ValidationInfo, SimpleNamespace(context=context))
    assert contract._is_schema_only(info) is expected


def test_require_env_var_set(live_system):
    """
    Test that a set variable passes.
    """
    live_system.env["SOME_VAR"] = "secret"
    contract._require_env_var("SOME_VAR", "encryption")


def test_require_env_var_unset(live_system):
    """
    Test that an unset variable fails, naming the variable and the feature that needs it.
    """
    with pytest.raises(ValueError, match="'SOME_VAR' to enable encryption"):
        contract._require_env_var("SOME_VAR", "encryption")


def test_require_env_var_error_never_contains_value(live_system):
    """
    Test that the error message shows a placeholder, never a secret.
    """
    with pytest.raises(ValueError, match=r"SOME_VAR=<secret> keystone install"):
        contract._require_env_var("SOME_VAR", "WiFi")


def test_require_packages_exist(live_system):
    """
    Test that names pacman resolves pass, and pacman is asked about all of them at once.
    """
    contract._require_packages_exist(["neovim", "git"])
    live_system.packages_not_found.assert_called_once_with(["neovim", "git"])


def test_require_packages_exist_missing(live_system):
    """
    Test that unresolved names fail, listing every one of them.
    """
    live_system.packages_not_found.return_value = ["foo", "bar"]

    with pytest.raises(ValueError, match="Not found in the official repositories: foo, bar"):
        contract._require_packages_exist(["neovim", "foo", "bar"])


def test_require_packages_exist_without_sync_dbs(live_system):
    """
    Test that missing sync databases fail before querying pacman, explaining how to fix it.
    """
    live_system.pacman_sync_dbs_present.return_value = False

    with pytest.raises(ValueError, match=r"pacman -Sy"):
        contract._require_packages_exist(["neovim"])
    live_system.packages_not_found.assert_not_called()


def test_require_packages_exist_pacman_error(live_system):
    """
    Test that a pacman failure becomes a validation error carrying pacman's message.
    """
    live_system.packages_not_found.side_effect = RuntimeError("pacman is not installed")

    with pytest.raises(ValueError, match="Could not check packages with pacman: pacman is not installed"):
        contract._require_packages_exist(["neovim"])
