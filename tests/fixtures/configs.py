"""
Builders for raw config data, as `yaml.safe_load` would return it: one pair per root model of a host's config
(`InstallSpec`, `SystemSpec`).

Each call returns a fresh dict, so tests can mutate it freely. Also the shape of the git config repo the
`config_origin` fixture builds.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .constants import DISK, PASSWORD_HASH, ROOT_PASSWORD_HASH, ROOT_SSH_KEY, SSH_KEY, WIFI_SSID


def minimal_install_data() -> dict[str, Any]:
    """
    Smallest valid `InstallSpec` data: only the required keys, everything else falls back to its default.
    """
    return {
        "storage": {
            "disk": DISK,
            "partitions": {"boot": "512 MiB", "root": "40 GiB"},
        },
    }


def minimal_system_data() -> dict[str, Any]:
    """
    Smallest valid `SystemSpec` data: only the required keys, everything else falls back to its default.
    """
    return {"system": {"user": {"name": "tester", "password": PASSWORD_HASH}}}


def full_install_data() -> dict[str, Any]:
    """
    `InstallSpec` data that sets every key, enabling every optional feature.
    """
    return {
        "storage": {
            "disk": DISK,
            "layout": "lvm",
            "partitions": {
                "boot": "1 GiB",
                "swap": "4 GiB",
                "root": "40 GiB",
                "var": "10 GiB",
                "home": "100%FREE",
            },
            "encryption": {"enabled": True},
            "lvm_config": {
                "vg_name": "vg-main",
                "lv_root_name": "root",
                "lv_home_name": "home",
                "lv_var_name": "var",
            },
        },
    }


def full_system_data() -> dict[str, Any]:
    """
    `SystemSpec` data that sets every key, enabling every optional feature.
    """
    return {
        "network": {
            "hostname": "box",
            "domain": "example.com",
            "default_if_names": True,
            "wifi": {"enabled": True, "ssid": WIFI_SSID},
        },
        "system": {
            "user": {"name": "tester", "password": PASSWORD_HASH, "root_password": ROOT_PASSWORD_HASH, "shell": "zsh"},
            "locale": "es_ES.UTF-8",
            "time_region": "Europe/Madrid",
            "keymap": "es",
        },
        "security": {
            "ssh": {
                "enabled": True,
                "ssh_key": SSH_KEY,
                "ssh_port": 2222,
                "permit_root_login": "prohibit-password",
                "ssh_root_key": ROOT_SSH_KEY,
            },
        },
        "packages": {
            "video_drivers": {"mode": "manual", "packages": ["mesa"]},
            "install_paru": True,
            "extra": ["neovim", "base-devel"],
        },
        "desktop": {"environment": "kde"},
    }


@dataclass
class ConfigOrigin:
    """
    A git config repo to clone from, with a known history (see `config_origin`).
    """

    path: Path
    v1: str
    """Full SHA of the first commit, tagged `v1`."""
