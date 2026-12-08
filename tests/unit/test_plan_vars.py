"""
Suite of tests for the variables `Plan` hands to Ansible and the secrets it keeps apart from them.
"""

import json
from pathlib import Path

import pytest

from keystone import plan as plan_module
from keystone.contract import MachineConfig
from keystone.plan import Plan
from tests.fixtures import (
    LUKS_ENV_VAR,
    LUKS_PASSPHRASE,
    MACHINE_CONFIG,
    PASSWORD_HASH,
    ROOT_PASSWORD_HASH,
    VALID_HOST,
    WIFI_ENV_VAR,
    WIFI_IFACE,
    WIFI_PASSPHRASE,
    WIFI_SSID,
)

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def plan_for(secrets_env, make_install, make_system):
    """
    Build a `Plan` from raw `install.yml` and `system.yml` data, validated against the mocked live system with
    every secret set.
    """

    def _plan(install_data: dict, system_data: dict) -> Plan:
        return Plan(make_install(install_data), make_system(system_data), MACHINE_CONFIG)

    return _plan


@pytest.fixture
def full_plan(plan_for, full_install, full_system) -> Plan:
    """
    Plan of the config that enables every optional feature.
    """
    return plan_for(full_install, full_system)


# ----------------------
# Tests - base variables
# ----------------------


def test_base_variables(plan_for, install_data, system_data):
    """
    Test the fixed variables every plan carries.
    """
    ansible_vars = plan_for(install_data, system_data).ansible_vars

    assert ansible_vars["parted_unit"] == "MiB"
    assert ansible_vars["system_root"] == "/mnt"
    assert ansible_vars["disk_sentinel_path"] == "/run/keystone/disk_done"
    assert ansible_vars["is_boot_efi"] is True


def test_machine_file_variable(plan_for, install_data, system_data):
    """
    Test that the machine file reaches Ansible already rendered, with the path it is written to on the target.
    """
    machine_file = plan_for(install_data, system_data).ansible_vars["machine_file"]

    assert machine_file == {"path": "/etc/keystone/machine.yml", "content": MACHINE_CONFIG.render()}


def test_working_copy_variable(secrets_env, make_install, make_system, install_data, system_data):
    """
    Test that a local repo is cloned to where the machine file points, at the ref it records.
    """
    machine = MachineConfig(repo="/home/tester/keystone-config", ref="main", host=VALID_HOST)

    plan = Plan(make_install(install_data), make_system(system_data), machine, Path("/root/keystone-config"))

    assert plan.ansible_vars["working_copy"] == {
        "source": "/root/keystone-config",
        "dest": "/home/tester/keystone-config",
        "version": "main",
    }


def test_no_working_copy_for_url(plan_for, install_data, system_data):
    """
    Test that without a local repo to clone (a URL) there is no working copy.
    """
    assert "working_copy" not in plan_for(install_data, system_data).ansible_vars


def test_config_values_reach_ansible(full_plan):
    """
    Test that both files are part of the variables, so roles can read the user's values.
    """
    ansible_vars = full_plan.ansible_vars

    assert ansible_vars["disks"]["layout"] == "lvm"
    assert ansible_vars["network"]["hostname"] == "box"
    assert ansible_vars["system"]["user"]["name"] == "tester"
    assert ansible_vars["security"]["ssh"]["ssh_port"] == 2222
    assert ansible_vars["extras"]["dotfiles_repo"] == "https://github.com/example/dotfiles"


def test_unset_values_are_left_out(plan_for, install_data, system_data):
    """
    Test that unset optional values are dropped, so roles can test them with `is defined`.
    """
    ansible_vars = plan_for(install_data, system_data).ansible_vars

    assert "domain" not in ansible_vars["network"]
    assert "dotfiles_repo" not in ansible_vars["extras"]
    assert "swap" not in ansible_vars["disks"]["partitions"]


def test_ansible_vars_are_json_serializable(full_plan):
    """
    Test that the variables survive JSON, which is how ansible-runner passes them.
    """
    assert json.loads(json.dumps(full_plan.ansible_vars)) == full_plan.ansible_vars


@pytest.mark.parametrize("efi", [True, False])
def test_boot_mode_variable(secrets_env, plan_for, install_data, system_data, efi):
    """
    Test that the detected boot mode reaches Ansible.
    """
    secrets_env.is_boot_efi.return_value = efi
    assert plan_for(install_data, system_data).ansible_vars["is_boot_efi"] is efi


# ----------------------
# Tests - mkinitcpio hooks
# ----------------------


_BASE_HOOKS = [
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
]


@pytest.mark.parametrize(
    "layout, encrypted, extra_hooks",
    [
        ("standard", False, []),
        ("standard", True, ["encrypt"]),
        ("lvm", False, ["lvm2"]),
        ("lvm", True, ["encrypt", "lvm2"]),
    ],
)
def test_mkinitcpio_hooks(plan_for, install_data, system_data, layout, encrypted, extra_hooks):
    """
    Test the hook order: block, then encrypt, then lvm2, then filesystems. Unlocking must happen before LVM scans.
    """
    install_data["disks"].update({"layout": layout, "encryption": {"enabled": encrypted}})
    hooks = plan_for(install_data, system_data).ansible_vars["mkinitcpio_hooks"]

    assert hooks == [*_BASE_HOOKS, *extra_hooks, "filesystems", "fsck"]


# ----------------------
# Tests - packages
# ----------------------


@pytest.mark.parametrize("shell, expected", [("bash", []), ("zsh", ["zsh"]), ("fish", ["fish"]), (None, [])])
def test_extra_base_packages(plan_for, install_data, system_data, shell, expected):
    """
    Test that a shell other than bash (already in base) is installed with the base system.
    """
    system_data["system"]["user"]["shell"] = shell
    assert plan_for(install_data, system_data).ansible_vars["extra_base_packages"] == expected


def test_gpu_drivers_none(secrets_env, plan_for, install_data, system_data):
    """
    Test that mode "none" installs no drivers and never detects GPUs.
    """
    assert plan_for(install_data, system_data).ansible_vars["gpu_drivers_packages"] == []
    secrets_env.detect_gpus.assert_not_called()


def test_gpu_drivers_manual(secrets_env, plan_for, install_data, system_data):
    """
    Test that manual mode installs exactly the listed packages, without detecting GPUs.
    """
    system_data["packages"] = {"video_drivers": {"mode": "manual", "packages": ["nvidia-open", "nvidia-utils"]}}

    assert plan_for(install_data, system_data).ansible_vars["gpu_drivers_packages"] == ["nvidia-open", "nvidia-utils"]
    secrets_env.detect_gpus.assert_not_called()


@pytest.mark.parametrize(
    "gpus, expected",
    [
        ([("nvidia", "TU104")], ["nvidia-open"]),
        ([("amd", "")], ["mesa", "vulkan-radeon", "libva-mesa-driver"]),
        ([("intel", "")], ["mesa", "vulkan-intel", "intel-media-driver"]),
        ([("qemu", "")], ["mesa"]),
        ([("virtualbox", "")], ["mesa"]),
        ([("vmware", "")], ["mesa", "open-vm-tools"]),
        (
            [("intel", ""), ("amd", "")],
            ["mesa", "vulkan-intel", "intel-media-driver", "vulkan-radeon", "libva-mesa-driver"],
        ),
        ([("intel", ""), ("nvidia", "AD102")], ["mesa", "vulkan-intel", "intel-media-driver", "nvidia-open"]),
    ],
)
def test_gpu_drivers_auto(secrets_env, plan_for, install_data, system_data, gpus, expected):
    """
    Test that auto mode installs the drivers of every detected vendor, without duplicates, in detection order.
    """
    secrets_env.detect_gpus.return_value = gpus
    system_data["packages"] = {"video_drivers": {"mode": "auto"}}

    assert plan_for(install_data, system_data).ansible_vars["gpu_drivers_packages"] == expected


@pytest.mark.parametrize(
    "desktop_env, service, sample_package",
    [("gnome", "gdm", "gnome"), ("kde", "sddm", "plasma")],
)
def test_desktop_environment(plan_for, install_data, system_data, desktop_env, service, sample_package):
    """
    Test that a desktop environment brings its packages and display manager service.
    """
    system_data["packages"] = {"desktop_env": desktop_env}
    ansible_vars = plan_for(install_data, system_data).ansible_vars

    assert ansible_vars["dm_service"] == service
    assert sample_package in ansible_vars["de_packages"]
    assert {"wayland", "pipewire"} <= set(ansible_vars["de_packages"])


def test_no_desktop_environment(plan_for, install_data, system_data):
    """
    Test that without a desktop environment there are no DE packages or display manager.
    """
    assert not {"de_packages", "dm_service"} & plan_for(install_data, system_data).ansible_vars.keys()


# ----------------------
# Tests - Wi-Fi
# ----------------------


def test_wifi_interface_variable(secrets_env, full_plan):
    """
    Test that the detected wireless interface reaches Ansible when Wi-Fi is enabled.
    """
    assert full_plan.ansible_vars["wifi_iface"] == WIFI_IFACE


def test_wifi_disabled_skips_interface(secrets_env, plan_for, install_data, system_data):
    """
    Test that without Wi-Fi no interface is detected or passed.
    """
    assert "wifi_iface" not in plan_for(install_data, system_data).ansible_vars
    secrets_env.wifi_interface.assert_not_called()


def test_derive_wifi_psk_ieee_test_vector():
    """
    Test the PSK derivation against the IEEE 802.11i-2004 test vector (passphrase "password", SSID "IEEE").
    """
    psk = plan_module._derive_wifi_psk("IEEE", "password")
    assert psk == "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"


def test_derive_wifi_psk_shape():
    """
    Test that the PSK is 64 hex characters (256 bits), as iwd and NetworkManager expect.
    """
    psk = plan_module._derive_wifi_psk(WIFI_SSID, WIFI_PASSPHRASE)

    assert len(psk) == 64
    int(psk, 16)


# ----------------------
# Tests - secrets
# ----------------------


def test_secrets_minimal(plan_for, install_data, system_data):
    """
    Test that a config without optional secrets only carries the user's password hash.
    """
    assert plan_for(install_data, system_data).secrets == {"user_password": PASSWORD_HASH}


def test_secrets_full(full_plan):
    """
    Test that every secret is collected: both hashes, the derived PSK (never the passphrase) and the LUKS passphrase.
    """
    assert full_plan.secrets == {
        "user_password": PASSWORD_HASH,
        "root_password": ROOT_PASSWORD_HASH,
        "wifi_psk": plan_module._derive_wifi_psk(WIFI_SSID, WIFI_PASSPHRASE),
        "luks_passphrase": LUKS_PASSPHRASE,
    }


def test_secrets_never_in_ansible_vars(full_plan):
    """
    Test that no secret value, nor the Wi-Fi passphrase, appears anywhere in the variables passed as extravars.
    """
    dumped = json.dumps(full_plan.ansible_vars)

    for value in [*full_plan.secrets.values(), WIFI_PASSPHRASE]:
        assert value not in dumped


def test_password_fields_removed_from_user(full_plan):
    """
    Test that the user section keeps its other fields but loses both password hashes.
    """
    assert full_plan.ansible_vars["system"]["user"] == {"name": "tester", "shell": "zsh"}


def test_secrets_read_custom_env_vars(secrets_env, plan_for, full_install, full_system):
    """
    Test that secrets come from the configured variables, not the defaults.
    """
    full_install["disks"]["encryption"]["passphrase_env_var"] = "MY_LUKS"
    full_system["network"]["wifi"]["passphrase_env_var"] = "MY_PSK"
    secrets_env.env.update({"MY_LUKS": "custom-luks", "MY_PSK": "custom-psk"})

    plan = plan_for(full_install, full_system)

    assert plan.secrets["luks_passphrase"] == "custom-luks"
    assert plan.secrets["wifi_psk"] == plan_module._derive_wifi_psk(WIFI_SSID, "custom-psk")
    assert plan.secret_env_vars == ["MY_PSK", "MY_LUKS"]


@pytest.mark.parametrize(
    "wifi, encrypted, expected",
    [
        (False, False, []),
        (True, False, [WIFI_ENV_VAR]),
        (False, True, [LUKS_ENV_VAR]),
        (True, True, [WIFI_ENV_VAR, LUKS_ENV_VAR]),
    ],
)
def test_secret_env_vars(plan_for, install_data, system_data, wifi, encrypted, expected):
    """
    Test that only the variables of enabled features are listed for blanking.
    """
    install_data["disks"]["encryption"] = {"enabled": encrypted}
    system_data["network"] = {"wifi": {"enabled": wifi, "ssid": WIFI_SSID}}

    assert plan_for(install_data, system_data).secret_env_vars == expected


@pytest.mark.parametrize(
    "section, env_var, feature",
    [("encryption", LUKS_ENV_VAR, "Encryption"), ("wifi", WIFI_ENV_VAR, "WiFi")],
)
def test_secrets_missing_env_var_is_a_bug(
    live_system, make_install, make_system, install_data, system_data, section, env_var, feature
):
    """
    Test that reaching the plan without a secret the contract requires fails loudly: it means validation was skipped.
    """
    if section == "encryption":
        install_data["disks"]["encryption"] = {"enabled": True}
    else:
        system_data["network"] = {"wifi": {"enabled": True, "ssid": WIFI_SSID}}
    install = make_install(install_data, schema_only=True)
    system = make_system(system_data, schema_only=True)

    with pytest.raises(ValueError, match=f"{feature} is enabled but '{env_var}' is unset"):
        Plan(install, system, MACHINE_CONFIG)


def test_secrets_missing_ssid_is_a_bug(secrets_env, make_install, make_system, install_data, system_data):
    """
    Test that an enabled Wi-Fi without SSID, which the contract rejects, fails loudly if it ever reaches the plan.
    """
    system_data["network"] = {"wifi": {"enabled": True, "ssid": WIFI_SSID}}
    system = make_system(system_data)
    system.network.wifi.ssid = None

    with pytest.raises(ValueError, match="no SSID is set"):
        Plan(make_install(install_data), system, MACHINE_CONFIG)
