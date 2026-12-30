"""
Constants used in the tests.
"""

from pathlib import Path

from keystone.contract import MachineConfig

# ----------------------
# Paths
# ----------------------

REPO_ROOT = Path(__file__).resolve().parents[2]
"""This checkout's root."""

LIVE_REPO = "/root/keystone-config"
"""Where the integration tests generate the config repo in the live system."""

_ROOT = Path(__file__).parent.resolve() / "data"

LSBLK_OUTPUT = _ROOT / "lsblk.json"
LSBLK_SIZES_OUTPUT = _ROOT / "lsblk_sizes.json"
LSBLK_DISKS_OUTPUT = _ROOT / "lsblk_disks.json"
LSPCI_OUTPUT = _ROOT / "lspci.txt"
IW_DEV_OUTPUT = _ROOT / "iw_dev.txt"
LOCALE_GEN = _ROOT / "locale.gen"
STATE_V1 = _ROOT / "state_v1.json"
"""A state file in `state_version` 1, as keystone 0.1 writes it: every version stays readable (ADR-0011)."""
SCHEMA_1 = _ROOT / "schema-1"
"""A config in schema 1 with only what it requires, and `expected.json`, what it means (ADR-0016)."""
VALID_REPO = _ROOT / "repo"
VALID_HOST = "test"
VALID_CONFIG_FILE = VALID_REPO / "hosts" / VALID_HOST / "config.yml"

MACHINE_CONFIG = MachineConfig(repo="https://example.com/config.git", ref="main", host=VALID_HOST)
"""What an installed test machine follows: the `machine.yml` a `Plan` writes."""

# ----------------------
# Sizes
# ----------------------

MIB = 1024**2
GIB = 1024**3

DISK_USABLE_BYTES = 100 * GIB
"""Usable space the fake disk reports, after all reserves."""

# ----------------------
# Values
# ----------------------

DISK = "/dev/vda"
DISK_BY_ID = "/dev/disk/by-id/virtio-keystone-test"
"""A link to `DISK`, as `init` writes it."""
NVME_DISK = "/dev/nvme0n1"

PASSWORD_HASH = "$6$dummysalt$Gq0vF0zQ2pV3l5yXq1o8pT0b9m7c6n5x4z3w2v1u0t9s8r7q6p5o4n3m2l1k0j9i8h7g6f5e4d3c2b1a0"
ROOT_PASSWORD_HASH = "$6$rootsalt$Zz9yY8xX7wW6vV5uU4tT3sS2rR1qQ0pP9oO8nN7mM6lL5kK4jJ3iI2hH1gG0fF9eE8dD7cC6bB5aA4"

SSH_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDummyKeyForTestsOnly0123456789abcdefghijk user@host"
ROOT_SSH_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIDummyRootKeyForTestsOnly0123456789abcdefgh root@host"

LUKS_ENV_VAR = "KEYSTONE_LUKS_PASSPHRASE"
LUKS_PASSPHRASE = "dummy-luks-passphrase"
WIFI_ENV_VAR = "KEYSTONE_WIFI_PSK"
WIFI_PASSPHRASE = "dummy-wifi-passphrase"
WIFI_SSID = "home-network"
WIFI_IFACE = "wlan0"
