"""
Suite of tests for the variables `Plan` hands to Ansible and the secrets it keeps apart from them.
"""

import json
from pathlib import Path

import pytest

from keystone import plan as plan_module
from keystone.contract import MachineConfig
from keystone.plan import Plan
from keystone.state import AuthorizedKey, Managed
from tests.fixtures import (
    DISK,
    DISK_BY_ID,
    LUKS_ENV_VAR,
    LUKS_PASSPHRASE,
    MACHINE_CONFIG,
    PASSWORD_HASH,
    ROOT_PASSWORD_HASH,
    ROOT_SSH_KEY,
    SSH_KEY,
    VALID_HOST,
    WIFI_ENV_VAR,
    WIFI_IFACE,
    WIFI_PASSPHRASE,
    WIFI_SSID,
)

# The plans cover every layout, standard with encryption and swap included: that it can't hibernate is the contract's
# warning, tested in `test_contract_models`
pytestmark = pytest.mark.filterwarnings("ignore::keystone.exceptions.UnableToHibernate")

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def plan_for(secrets_env, make_install, make_system):
    """
    Build a `Plan` from raw `InstallSpec` and `SystemSpec` data, validated against the mocked live system with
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
    assert ansible_vars["keystone_package"] == "/tmp/keystone.pkg.tar.zst"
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

    assert ansible_vars["storage"]["layout"] == "lvm"
    assert ansible_vars["network"]["hostname"] == "box"
    assert ansible_vars["system"]["user"]["name"] == "tester"
    assert ansible_vars["security"]["ssh"]["ssh_port"] == 2222


def test_unset_values_are_left_out(plan_for, install_data, system_data):
    """
    Test that unset optional values are dropped, so roles can test them with `is defined`.
    """
    ansible_vars = plan_for(install_data, system_data).ansible_vars

    assert "domain" not in ansible_vars["network"]
    assert "swap" not in ansible_vars["storage"]["partitions"]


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


@pytest.mark.parametrize("efi", [True, False])
def test_grub_packages(secrets_env, plan_for, install_data, system_data, efi):
    """
    Test that GRUB always comes with its packages, and `efibootmgr` only in UEFI mode, where it writes the boot entry.
    """
    secrets_env.is_boot_efi.return_value = efi
    grub_packages = plan_for(install_data, system_data).ansible_vars["grub_packages"]

    assert "grub" in grub_packages
    assert ("efibootmgr" in grub_packages) is efi


@pytest.mark.parametrize("layout", ["standard", "lvm"])
def test_base_system_packages(plan_for, install_data, system_data, layout):
    """
    Test that pacstrap installs the base system, and the LVM tools only for an LVM layout.
    """
    install_data["storage"]["layout"] = layout
    base_system_packages = plan_for(install_data, system_data).ansible_vars["base_system_packages"]

    assert {"base", "linux"} <= set(base_system_packages)
    assert ("lvm2" in base_system_packages) is (layout == "lvm")


def test_hosts_entry(full_plan):
    """
    Test that /etc/hosts maps 127.0.1.1 to the hostname and its FQDN.
    """
    assert full_plan.ansible_vars["hosts_entry"] == "127.0.1.1 box box.example.com"


def test_hosts_entry_without_domain(plan_for, install_data, system_data):
    """
    Test that without a domain the FQDN falls back to `localdomain`.
    """
    ansible_vars = plan_for(install_data, system_data).ansible_vars
    hostname = ansible_vars["network"]["hostname"]

    assert ansible_vars["hosts_entry"] == f"127.0.1.1 {hostname} {hostname}.localdomain"


# ----------------------
# Tests - disk wipe
# ----------------------


def test_nothing_to_wipe_on_blank_disk(plan_for, install_data, system_data):
    """
    Test that a disk without volume groups or open LUKS containers leaves nothing to remove or close.
    """
    ansible_vars = plan_for(install_data, system_data).ansible_vars

    assert ansible_vars["vgs_to_wipe"] == []
    assert ansible_vars["crypts_to_close"] == []


def test_vgs_to_wipe(secrets_env, plan_for, install_data, system_data):
    """
    Test that every volume group on the target disk is removed, whatever its name, sorted, and that the volume groups
    of other disks are left alone.
    """
    secrets_env.list_volume_groups.return_value = {"vg0": {DISK}, "data": {DISK}, "other": {"/dev/sdb"}}
    assert plan_for(install_data, system_data).ansible_vars["vgs_to_wipe"] == ["data", "vg0"]


def test_vgs_to_wipe_disk_given_by_link(secrets_env, plan_for, disk_by_id, system_data):
    """
    Test that the volume groups on the target disk are found when the disk is given by a link: `pvs` reports the
    kernel's path, while Ansible gets the disk as the config gives it.
    """
    secrets_env.list_volume_groups.return_value = {"vg0": {DISK}, "other": {"/dev/sdb"}}
    ansible_vars = plan_for(disk_by_id, system_data).ansible_vars

    assert ansible_vars["vgs_to_wipe"] == ["vg0"]
    assert ansible_vars["storage"]["disk"] == DISK_BY_ID


def test_crypts_to_close(secrets_env, plan_for, install_data, system_data):
    """
    Test that the LUKS containers open on the target disk are closed.
    """
    crypts = ["/dev/mapper/crypt_lvm_pv", "/dev/mapper/crypt_data"]
    secrets_env.list_crypt_devices.return_value = crypts

    assert plan_for(install_data, system_data).ansible_vars["crypts_to_close"] == crypts
    secrets_env.list_crypt_devices.assert_called_once_with(DISK)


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
    "layout, encrypted, swap, extra_hooks",
    [
        ("standard", False, False, []),
        ("standard", False, True, ["resume"]),
        ("standard", True, False, ["encrypt"]),
        ("standard", True, True, ["encrypt"]),  # The initramfs can't unlock crypt_swap: no resume
        ("lvm", False, False, ["lvm2"]),
        ("lvm", False, True, ["lvm2", "resume"]),
        ("lvm", True, False, ["encrypt", "lvm2"]),
        ("lvm", True, True, ["encrypt", "lvm2", "resume"]),
    ],
)
def test_mkinitcpio_hooks(plan_for, install_data, system_data, layout, encrypted, swap, extra_hooks):
    """
    Test the hook order: block, then encrypt, then lvm2, then resume, then filesystems. Unlocking must happen before
    LVM scans, and both before resume looks for the swap device, which must happen before root is mounted.

    `resume` is only there when there is swap the initramfs can reach: any LVM layout, or an unencrypted standard one.
    """
    install_data["storage"].update({"layout": layout, "encryption": {"enabled": encrypted}})
    if swap:
        install_data["storage"]["partitions"]["swap"] = "4 GiB"
    ansible_vars = plan_for(install_data, system_data).ansible_vars

    assert ansible_vars["mkinitcpio_hooks"] == [*_BASE_HOOKS, *extra_hooks, "filesystems", "fsck"]
    assert ansible_vars["enable_resume"] is ("resume" in extra_hooks)


# ----------------------
# Tests - packages
# ----------------------


@pytest.mark.parametrize(
    "video_drivers, expected",
    [
        ({"mode": "none"}, []),
        ({"mode": "manual", "packages": ["nvidia-open", "nvidia-utils"]}, ["nvidia-open", "nvidia-utils"]),
    ],
)
def test_gpu_drivers_without_detection(secrets_env, plan_for, install_data, system_data, video_drivers, expected):
    """
    Test that mode "none" installs no drivers and manual mode exactly the listed packages, neither detecting GPUs.
    """
    system_data["packages"] = {"video_drivers": video_drivers}

    assert plan_for(install_data, system_data).ansible_vars["gpu_drivers_packages"] == expected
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
    "environment, service, sample_package",
    [("gnome", "gdm", "gnome"), ("kde", "sddm", "plasma")],
)
def test_desktop_environment(plan_for, install_data, system_data, environment, service, sample_package):
    """
    Test that a desktop environment brings its packages and display manager service.
    """
    system_data["desktop"] = {"environment": environment}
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
# Tests - SSH
# ----------------------


def test_root_authorized_key(full_plan):
    """
    Test that root's key reaches the `security` role when SSH lets root in.
    """
    assert full_plan.ansible_vars["root_authorized_key"] == ROOT_SSH_KEY


@pytest.mark.parametrize(
    "ssh",
    [
        pytest.param(
            {"enabled": False, "permit_root_login": "prohibit-password", "ssh_root_key": ROOT_SSH_KEY},
            id="ssh-disabled",
        ),
        pytest.param(
            {"enabled": True, "ssh_key": SSH_KEY, "permit_root_login": "no", "ssh_root_key": ROOT_SSH_KEY},
            id="root-login-off",
            # The key is ignored with a warning, tested in `test_contract_models`
            marks=pytest.mark.filterwarnings("ignore::keystone.exceptions.IgnoredRootSSHKey"),
        ),
    ],
)
def test_no_root_authorized_key(plan_for, install_data, system_data, ssh):
    """
    Test that root gets no key when SSH is disabled or doesn't let root in.
    """
    system_data["security"] = {"ssh": ssh}
    assert "root_authorized_key" not in plan_for(install_data, system_data).ansible_vars


# ----------------------
# Tests - Wi-Fi
# ----------------------


def test_wifi_interface_variable(secrets_env, full_plan):
    """
    Test that the detected wireless interface reaches Ansible when Wi-Fi is enabled.
    """
    assert full_plan.ansible_vars["wifi_iface"] == WIFI_IFACE


@pytest.mark.parametrize(
    "ssid, file_name",
    [
        ("home", "home"),
        ("Café ☕", "Café ☕"),
        ("a.b", "a.b"),  # Only a leading dot is escaped
        ("Casa/5G", "Casa%2F5G"),
        ("a%2Fb", "a%252Fb"),  # Escaping `%` first keeps it apart from "a/b"
        (".hidden", "%2Ehidden"),
        ("../../x", "%2E.%2F..%2Fx"),
    ],
)
def test_wifi_profile_path(ssid, file_name):
    """
    Test that the Wi-Fi profile is named after the SSID in NetworkManager's connection profiles, escaped so that it
    stays in that directory, isn't hidden and doesn't share its name with another SSID's.
    """
    assert plan_module._wifi_profile_path(ssid) == Path(
        f"/etc/NetworkManager/system-connections/{file_name}.nmconnection"
    )


@pytest.mark.parametrize(
    "ssid, file_name",
    [
        ("home", "home"),
        ("My Net_5-G", "My Net_5-G"),  # Spaces, `_` and `-` stay as they are
        ("Casa/5G", "=436173612f3547"),
        ("a.b", "=612e62"),
        ("Café", "=436166c3a9"),  # Only ASCII letters stay: UTF-8 bytes, lowercase hex
        ("it's", "=69742773"),
    ],
)
def test_iwd_profile_path(ssid, file_name):
    """
    Test that the live ISO's iwd profile is named after the SSID as iwd expects: as it is when plain, hex otherwise.
    """
    assert plan_module._iwd_profile_path(ssid) == Path(f"/var/lib/iwd/{file_name}.psk")


def test_iwd_profile_variable(secrets_env, full_plan):
    """
    Test that the live ISO play gets the iwd profile's path when Wi-Fi is enabled.
    """
    assert full_plan.ansible_vars["wifi_iwd_profile_path"] == str(plan_module._iwd_profile_path(WIFI_SSID))


@pytest.mark.parametrize(
    "value, escaped",
    [
        ("home", "home"),
        ("back\\slash", "back\\\\slash"),
        (" lead space", "\\slead space"),
        ("  two spaces", "\\s two spaces"),  # Only the first one: GLib keeps the spaces after it
        ("\\ x", "\\\\ x"),  # The space isn't leading once the backslash comes first
        ("trailing space ", "trailing space "),
        ("a;b#c=d", "a;b#c=d"),
        ("Café ☕", "Café ☕"),
    ],
)
def test_escape_key_file_value(value, escaped):
    """
    Test that a value is escaped as GLib, and so NetworkManager, reads it back: a backslash and a leading space only.
    """
    assert plan_module._escape_key_file_value(value) == escaped


@pytest.mark.parametrize(
    "ssid, ssid_bytes",
    [
        ("home", [104, 111, 109, 101]),
        ("Café ☕", [67, 97, 102, 195, 169, 32, 226, 152, 149]),  # As `nmcli` writes it
    ],
)
def test_wifi_profile_variables(plan_for, install_data, system_data, ssid, ssid_bytes):
    """
    Test that the network role gets the profile's path, its escaped id and the SSID as UTF-8 bytes.
    """
    system_data["network"] = {"wifi": {"enabled": True, "ssid": ssid}}
    ansible_vars = plan_for(install_data, system_data).ansible_vars

    assert ansible_vars["wifi_profile_path"] == str(plan_module._wifi_profile_path(ssid))
    assert ansible_vars["wifi_profile_id"] == plan_module._escape_key_file_value(ssid)
    assert ansible_vars["wifi_ssid_bytes"] == ssid_bytes


@pytest.mark.parametrize("ssid", [None, WIFI_SSID])
def test_wifi_disabled_skips_profile(secrets_env, plan_for, install_data, system_data, ssid):
    """
    Test that without Wi-Fi there is no profile to write nor PSK to derive, even with an SSID set.
    """
    system_data["network"] = {"wifi": {"enabled": False, "ssid": ssid}}
    plan = plan_for(install_data, system_data)

    wifi_vars = {"wifi_iface", "wifi_iwd_profile_path", "wifi_profile_path", "wifi_profile_id", "wifi_ssid_bytes"}
    assert not wifi_vars & plan.ansible_vars.keys()
    assert "wifi_psk" not in plan.secrets
    assert plan.managed.files == []


def test_wifi_disabled_skips_interface(secrets_env, plan_for, install_data, system_data):
    """
    Test that without Wi-Fi no interface is detected or passed.
    """
    assert "wifi_iface" not in plan_for(install_data, system_data).ansible_vars
    secrets_env.wifi_interface.assert_not_called()


def test_derive_wifi_psk_ieee_test_vector():
    """
    Test the PSK derivation against the IEEE 802.11i-2004 test vector (passphrase "password", SSID "IEEE"): 64 hex
    characters (256 bits), as iwd and NetworkManager expect.
    """
    psk = plan_module._derive_wifi_psk("IEEE", "password")
    assert psk == "f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e"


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
    full_install["storage"]["encryption"]["passphrase_env_var"] = "MY_LUKS"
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
    install_data["storage"]["encryption"] = {"enabled": encrypted}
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
        install_data["storage"]["encryption"] = {"enabled": True}
    else:
        system_data["network"] = {"wifi": {"enabled": True, "ssid": WIFI_SSID}}
    install = make_install(install_data, schema_only=True)
    system = make_system(system_data, schema_only=True)

    with pytest.raises(ValueError, match=f"{feature} is enabled but '{env_var}' is unset"):
        Plan(install, system, MACHINE_CONFIG)


def test_missing_ssid_is_a_bug(secrets_env, make_install, make_system, install_data, system_data):
    """
    Test that an enabled Wi-Fi without SSID, which the contract rejects, fails loudly if it ever reaches the plan.
    """
    system_data["network"] = {"wifi": {"enabled": True, "ssid": WIFI_SSID}}
    system = make_system(system_data)
    system.network.wifi.ssid = None

    with pytest.raises(ValueError, match="no SSID is set"):
        Plan(make_install(install_data), system, MACHINE_CONFIG)


# ----------------------
# Tests - managed
# ----------------------


def test_managed_of_every_feature(full_plan):
    """
    Test that a run records every package, service, key and file it applies because the config declares it: the extra
    packages, the drivers, the shell, SSH, paru and the desktop environment, sorted and without duplicates.
    """
    managed = full_plan.managed
    kde = set(plan_module._DESKTOP_ENV_PACKAGES["kde"])

    assert {"neovim", "mesa", "zsh", "openssh", "paru-bin"} | kde <= set(managed.packages)
    assert managed.packages == sorted(set(managed.packages))
    assert managed.services == ["sddm", "sshd"]
    assert managed.authorized_keys == [
        AuthorizedKey(user="root", key=ROOT_SSH_KEY),
        AuthorizedKey(user="tester", key=SSH_KEY),
    ]
    assert managed.files == [Path(full_plan.ansible_vars["wifi_profile_path"])]


def test_managed_of_minimal_config(plan_for, install_data, system_data):
    """
    Test that a config declaring nothing optional manages nothing: what it installs, keystone installs on every system.
    """
    assert plan_for(install_data, system_data).managed == Managed(
        packages=[], services=[], authorized_keys=[], files=[]
    )


@pytest.mark.parametrize("layout", ["standard", "lvm"])
def test_managed_never_holds_always_installed_packages(plan_for, install_data, system_data, layout):
    """
    Test that a package keystone installs anyway is never recorded, even when the config declares it or derives it, in
    any layout: the base packages, `bash` as the shell, GRUB, `lvm2`, NetworkManager, and `git` as paru's dependency.
    """
    install_data["storage"]["layout"] = layout
    system_data["system"]["user"]["shell"] = "bash"
    system_data["packages"] = {
        "install_paru": True,
        "extra": ["base-devel", "linux", "grub", "efibootmgr", "lvm2", "networkmanager", "neovim"],
    }

    assert plan_for(install_data, system_data).managed.packages == ["neovim", "paru-bin"]


def test_managed_without_ssh(plan_for, install_data, system_data):
    """
    Test that with SSH disabled neither its package, its service nor its keys are recorded, though the keys are set.
    """
    system_data["security"] = {
        "ssh": {
            "enabled": False,
            "ssh_key": SSH_KEY,
            "permit_root_login": "prohibit-password",
            "ssh_root_key": ROOT_SSH_KEY,
        }
    }
    managed = plan_for(install_data, system_data).managed

    assert (managed.packages, managed.services, managed.authorized_keys) == ([], [], [])


# The key is ignored with a warning, tested in `test_contract_models`
@pytest.mark.filterwarnings("ignore::keystone.exceptions.IgnoredRootSSHKey")
def test_managed_root_key_only_when_root_logs_in(plan_for, install_data, system_data):
    """
    Test that root's key isn't recorded while SSH doesn't let root in: the role doesn't authorize it.
    """
    system_data["security"] = {
        "ssh": {"enabled": True, "ssh_key": SSH_KEY, "permit_root_login": "no", "ssh_root_key": ROOT_SSH_KEY}
    }
    user = system_data["system"]["user"]["name"]

    assert plan_for(install_data, system_data).managed.authorized_keys == [AuthorizedKey(user=user, key=SSH_KEY)]
