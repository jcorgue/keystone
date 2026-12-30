"""
Fixtures used in the tests: constants, config builders, files with test data and helpers to read errors.
"""

from .configs import ConfigOrigin, full_install_data, full_system_data, minimal_install_data, minimal_system_data
from .constants import (
    DISK,
    DISK_BY_ID,
    DISK_USABLE_BYTES,
    GIB,
    IW_DEV_OUTPUT,
    LIVE_REPO,
    LOCALE_GEN,
    LSBLK_DISKS_OUTPUT,
    LSBLK_OUTPUT,
    LSBLK_SIZES_OUTPUT,
    LSPCI_OUTPUT,
    LUKS_ENV_VAR,
    LUKS_PASSPHRASE,
    MACHINE_CONFIG,
    MIB,
    NVME_DISK,
    PASSWORD_HASH,
    REPO_ROOT,
    ROOT_PASSWORD_HASH,
    ROOT_SSH_KEY,
    SCHEMA_1,
    SSH_KEY,
    STATE_V1,
    VALID_CONFIG_FILE,
    VALID_HOST,
    VALID_REPO,
    WIFI_ENV_VAR,
    WIFI_IFACE,
    WIFI_PASSPHRASE,
    WIFI_SSID,
)
from .errors import validation_errors, warnings_of
