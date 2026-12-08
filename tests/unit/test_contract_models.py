"""
Suite of tests for the config models in `contract` and their validators.
"""

from collections.abc import Callable

import pytest
from pydantic import ValidationError

from keystone.contract import (
    DesktopEnvEnum,
    DriversModeEnum,
    LVMConfig,
    MachineConfig,
    PartitionLayoutEnum,
    ShellEnum,
    SSHPermitRootLoginEnum,
    load_spec_file,
)
from tests.fixtures import (
    DISK,
    GIB,
    LUKS_ENV_VAR,
    LUKS_PASSPHRASE,
    MIB,
    SSH_KEY,
    WIFI_ENV_VAR,
    WIFI_PASSPHRASE,
    WIFI_SSID,
)

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def broken_system(live_system):
    """
    Live system where every check fails: no disk, locale, timezone, keymap, Wi-Fi interface, GPU, sync DB or package.
    """
    live_system.disk_exists.return_value = False
    live_system.disk_usable_space.return_value = 0
    live_system.locale_exists.return_value = False
    live_system.timezone_exists.return_value = False
    live_system.keymap_exists.return_value = False
    live_system.wifi_interface.return_value = None
    live_system.detect_gpus.return_value = []
    live_system.pacman_sync_dbs_present.return_value = False
    live_system.packages_not_found.return_value = ["anything"]
    return live_system


def _error_locations(exc_info: pytest.ExceptionInfo[ValidationError]) -> list[tuple]:
    """
    Return the location of every error in a ValidationError, e.g. ("disks", "partitions", "root").
    """
    return [error["loc"] for error in exc_info.value.errors()]


def _spec_fixtures(request: pytest.FixtureRequest, kind: str, data: str = "data") -> tuple[Callable, dict]:
    """
    Return the factory and raw data of one host file: `kind` is "install" or "system", `data` is "data" (minimal)
    or "full".
    """
    data_fixture = f"{kind}_data" if data == "data" else f"full_{kind}"
    return request.getfixturevalue(f"make_{kind}"), request.getfixturevalue(data_fixture)


# ----------------------
# Tests - Config defaults
# ----------------------


def test_minimal_install_defaults(make_install, install_data):
    """
    Test that every optional key of `install.yml` falls back to its documented default.
    """
    install = make_install(install_data)

    assert install.disks.layout == PartitionLayoutEnum.STANDARD
    assert install.disks.encryption.enabled is False
    assert install.disks.encryption.passphrase_env_var == LUKS_ENV_VAR
    assert install.disks.lvm_config == LVMConfig()


def test_minimal_system_defaults(make_system, system_data):
    """
    Test that every optional key of `system.yml` falls back to its documented default, with the optional sections
    left out.
    """
    assert {"network", "security", "packages", "extras"}.isdisjoint(system_data)
    config = make_system(system_data)

    assert config.network.hostname == "keystone"
    assert config.network.domain is None
    assert config.network.default_if_names is False
    assert config.network.wifi.enabled is False
    assert config.network.wifi.passphrase_env_var == WIFI_ENV_VAR
    assert config.system.user.root_password is None
    assert config.system.user.shell == ShellEnum.BASH
    assert (config.system.locale, config.system.time_region, config.system.keymap) == (
        "en_US.UTF-8",
        "Europe/Madrid",
        "us",
    )
    assert config.security.ssh.enabled is False
    assert config.security.ssh.ssh_port == 22
    assert config.security.ssh.permit_root_login == SSHPermitRootLoginEnum.NO
    assert config.packages.video_drivers.mode == DriversModeEnum.NONE
    assert config.packages.desktop_env == DesktopEnvEnum.NONE
    assert config.packages.install_paru is True
    assert config.packages.extra == []
    assert config.extras.dotfiles_repo is None


@pytest.mark.parametrize("kind, section", [("install", "disks"), ("system", "system")])
def test_config_required_sections(request, kind, section):
    """
    Test that `disks` (install.yml) and `system` (system.yml) are required: they hold the only keys without a default.
    """
    make, data = _spec_fixtures(request, kind)
    del data[section]

    with pytest.raises(ValidationError) as exc_info:
        make(data, schema_only=True)

    assert (section,) in _error_locations(exc_info)


@pytest.mark.parametrize(
    "kind, path",
    [
        ("install", ("disks", "disk")),
        ("install", ("disks", "partitions")),
        ("install", ("disks", "partitions", "boot")),
        ("install", ("disks", "partitions", "root")),
        ("system", ("system", "user")),
        ("system", ("system", "user", "name")),
        ("system", ("system", "user", "password")),
    ],
)
def test_config_required_keys(request, kind, path):
    """
    Test that each required key is reported at its own location when missing.
    """
    make, data = _spec_fixtures(request, kind)
    parent = data
    for key in path[:-1]:
        parent = parent[key]
    del parent[path[-1]]

    with pytest.raises(ValidationError) as exc_info:
        make(data, schema_only=True)

    assert path in _error_locations(exc_info)


@pytest.mark.parametrize(
    "kind, path",
    [
        ("install", ("disks", "layout")),
        ("system", ("security",)),
        ("system", ("packages",)),
        ("system", ("extras",)),
        ("system", ("packages", "desktop_env")),
        ("system", ("packages", "video_drivers", "mode")),
        ("system", ("packages", "extra")),
        ("system", ("security", "ssh", "permit_root_login")),
        ("system", ("system", "user", "shell")),
    ],
)
def test_config_null_values_fall_back_to_defaults(request, kind, path):
    """
    Test that keys left empty in the YAML (None) behave like omitted keys where a default exists.
    """
    make, data = _spec_fixtures(request, kind, "full")
    parent = data
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = None if len(path) > 1 else {}

    make(data, schema_only=True)


@pytest.mark.parametrize(
    "kind, path",
    [
        ("install", ("dekstop_env",)),  # Typo at top level
        ("install", ("disks", "encryption", "enabeld")),  # Typo nested
        ("install", ("network",)),  # Belongs in system.yml
        ("system", ("packages", "extar")),
        ("system", ("system", "user", "passwd")),
        ("system", ("disks",)),  # Belongs in install.yml
        ("system", ("extras", "post_install_script")),  # Removed key
    ],
)
def test_unknown_keys_rejected(request, kind, path):
    """
    Test that an unknown key fails at its location instead of being silently ignored.
    """
    make, data = _spec_fixtures(request, kind, "full")
    parent = data
    for key in path[:-1]:
        parent = parent[key]
    parent[path[-1]] = {}

    with pytest.raises(ValidationError, match="Extra inputs are not permitted") as exc_info:
        make(data, schema_only=True)

    assert _error_locations(exc_info) == [path]


# ----------------------
# Tests - schema_only
# ----------------------


def test_schema_only_skips_every_live_check(broken_system, make_install, make_system, full_install, full_system):
    """
    Test that schema-only validation passes on a machine where every live check fails, without secrets set.
    """
    make_install(full_install, schema_only=True)
    make_system(full_system, schema_only=True)

    for probe in ("disk_exists", "locale_exists", "detect_gpus", "packages_not_found", "wifi_interface"):
        getattr(broken_system, probe).assert_not_called()


@pytest.mark.parametrize(
    "kind, locations",
    [
        # No secrets are set, so `disks.encryption` fails first and the disk check on `disks` itself never runs
        ("install", {("disks", "encryption")}),
        ("system", {("network", "wifi"), ("system",), ("packages", "video_drivers"), ("packages", "extra")}),
    ],
)
def test_full_validation_reports_every_failing_section(broken_system, request, kind, locations):
    """
    Test that full validation on a broken machine reports a problem in every section that checks the live system.
    """
    make, data = _spec_fixtures(request, kind, "full")

    with pytest.raises(ValidationError) as exc_info:
        make(data)

    assert set(_error_locations(exc_info)) == locations


def test_schema_only_still_checks_schema(make_system, system_data):
    """
    Test that schema-only validation still rejects malformed values.
    """
    system_data["system"]["user"]["password"] = "plaintext"

    with pytest.raises(ValidationError, match="mkpasswd"):
        make_system(system_data, schema_only=True)


# ----------------------
# Tests - EncryptionConfig
# ----------------------


def test_encryption_requires_passphrase_env_var(make_install, install_data):
    """
    Test that enabling encryption without the passphrase variable fails, naming the variable.
    """
    install_data["disks"]["encryption"] = {"enabled": True}

    with pytest.raises(ValidationError, match=f"'{LUKS_ENV_VAR}' to enable encryption"):
        make_install(install_data)


def test_encryption_with_passphrase_env_var(live_system, make_install, install_data):
    """
    Test that encryption passes once the passphrase variable is set.
    """
    live_system.env[LUKS_ENV_VAR] = LUKS_PASSPHRASE
    install_data["disks"]["encryption"] = {"enabled": True}

    assert make_install(install_data).disks.encryption.enabled is True


def test_encryption_custom_env_var(live_system, make_install, install_data):
    """
    Test that a custom `passphrase_env_var` is the one checked.
    """
    live_system.env[LUKS_ENV_VAR] = LUKS_PASSPHRASE  # The default variable doesn't count
    install_data["disks"]["encryption"] = {"enabled": True, "passphrase_env_var": "MY_LUKS"}

    with pytest.raises(ValidationError, match="'MY_LUKS' to enable encryption"):
        make_install(install_data)

    live_system.env["MY_LUKS"] = LUKS_PASSPHRASE
    make_install(install_data)


def test_encryption_empty_env_var_counts_as_unset(live_system, make_install, install_data):
    """
    Test that an empty passphrase variable is rejected like an unset one.
    """
    live_system.env[LUKS_ENV_VAR] = ""
    install_data["disks"]["encryption"] = {"enabled": True}

    with pytest.raises(ValidationError, match=LUKS_ENV_VAR):
        make_install(install_data)


def test_encryption_schema_only_skips_env_var(make_install, install_data):
    """
    Test that schema-only validation doesn't need the passphrase variable.
    """
    install_data["disks"]["encryption"] = {"enabled": True}
    make_install(install_data, schema_only=True)


def test_encryption_disabled_ignores_env_var(make_install, install_data):
    """
    Test that disabled encryption never asks for the passphrase variable.
    """
    install_data["disks"]["encryption"] = {"enabled": False}
    make_install(install_data)


# ----------------------
# Tests - LVMConfig
# ----------------------


def test_lvm_config_defaults():
    """
    Test the default VG and LV names.
    """
    lvm = LVMConfig()
    assert (lvm.vg_name, lvm.lv_root_name, lvm.lv_home_name, lvm.lv_var_name) == ("vg0", "lv_root", "lv_home", "lv_var")


@pytest.mark.parametrize("partition, expected", [("root", "r"), ("home", "h"), ("var", "v")])
def test_lvm_config_get_lv_name(partition, expected):
    """
    Test that `get_lv_name` returns the configured LV name of each LVM partition.
    """
    lvm = LVMConfig(lv_root_name="r", lv_home_name="h", lv_var_name="v")
    assert lvm.get_lv_name(partition) == expected


@pytest.mark.parametrize("partition", ["boot", "swap", "lvm_pv", ""])
def test_lvm_config_get_lv_name_unknown_partition(partition):
    """
    Test that partitions outside the VG have no LV name.
    """
    with pytest.raises(KeyError, match="has no configured LV name"):
        LVMConfig().get_lv_name(partition)


@pytest.mark.parametrize("field", ["vg_name", "lv_root_name", "lv_home_name", "lv_var_name"])
def test_lvm_config_rejects_invalid_names(make_install, install_data, field):
    """
    Test that every LVM name is checked against lvm(8) rules.
    """
    install_data["disks"]["lvm_config"] = {field: "snapshot"}

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data, schema_only=True)

    assert ("disks", "lvm_config", field) in _error_locations(exc_info)


# ----------------------
# Tests - DiskConfig
# ----------------------


def test_disk_not_found(live_system, make_install, install_data):
    """
    Test that a disk missing on this machine fails, naming it.
    """
    live_system.disk_exists.return_value = False

    with pytest.raises(ValidationError, match=f"Disk '{DISK}' was not found"):
        make_install(install_data)
    live_system.disk_usable_space.assert_not_called()


@pytest.mark.parametrize("layout, encrypted", [("standard", False), ("standard", True), ("lvm", False), ("lvm", True)])
def test_disk_space_depends_on_layout(secrets_env, make_install, install_data, layout, encrypted):
    """
    Test that the usable space is asked for with the layout and encryption of the config.
    """
    install_data["disks"].update({"layout": layout, "encryption": {"enabled": encrypted}})
    make_install(install_data)

    secrets_env.disk_usable_space.assert_called_once_with(DISK, is_encrypted=encrypted, is_lvm=layout == "lvm")


def test_disk_exact_fit(live_system, make_install, install_data):
    """
    Test that partitions filling the disk exactly are accepted.
    """
    live_system.disk_usable_space.return_value = 512 * MIB + 40 * GIB
    make_install(install_data)


def test_disk_requested_exceeds_available(live_system, make_install, install_data):
    """
    Test that partitions larger than the disk fail, with both totals in the message.
    """
    live_system.disk_usable_space.return_value = 40 * GIB

    with pytest.raises(ValidationError, match=f"Requested partitions total 41472 MiB but '{DISK}' only has 40 GiB"):
        make_install(install_data)


def test_disk_counts_every_fixed_partition(live_system, make_install, install_data):
    """
    Test that swap, var and home count towards the requested total.
    """
    live_system.disk_usable_space.return_value = 60 * GIB
    install_data["disks"]["partitions"].update({"boot": "1 GiB", "swap": "4 GiB", "var": "5 GiB", "home": "11 GiB"})

    with pytest.raises(ValidationError, match="Requested partitions total 61 GiB"):
        make_install(install_data)


@pytest.mark.parametrize("partition", ["swap", "root", "var", "home"])
def test_disk_rest_of_disk_partition(live_system, make_install, install_data, partition):
    """
    Test that any partition can take the rest of the disk, which is excluded from the requested total.
    """
    install_data["disks"]["partitions"][partition] = "100%FREE"
    if partition != "root":
        install_data["disks"]["partitions"]["root"] = "40 GiB"
    make_install(install_data)


def test_disk_rest_of_disk_only_once(make_install, install_data):
    """
    Test that two partitions can't both take the rest of the disk.
    """
    install_data["disks"]["partitions"].update({"root": "100%FREE", "home": "100%FREE"})

    with pytest.raises(ValidationError, match="Only one partition can use the value '100%FREE'"):
        make_install(install_data)


@pytest.mark.parametrize(
    "partition, minimum, minimum_text",
    [
        ("boot", 512 * MIB, "512 MiB"),
        ("swap", 512 * MIB, "512 MiB"),
        ("root", 10 * GIB, "10 GiB"),
        ("var", 2 * GIB, "2 GiB"),
        ("home", 1 * GIB, "1 GiB"),
    ],
)
def test_disk_rest_of_disk_minimum(live_system, make_install, install_data, partition, minimum, minimum_text):
    """
    Test that the remaining space must clear the minimum of the partition taking it, and exactly the minimum passes.
    """
    partitions = {"boot": "512 MiB", "root": "40 GiB"}
    partitions[partition] = "100%FREE"
    install_data["disks"]["partitions"] = partitions
    fixed = sum(512 * MIB if name == "boot" else 40 * GIB for name in partitions if name != partition)

    live_system.disk_usable_space.return_value = fixed + minimum
    make_install(install_data)

    live_system.disk_usable_space.return_value = fixed + minimum - MIB
    with pytest.raises(ValidationError, match=f"Minimum size for partition '{partition}' is {minimum_text}"):
        make_install(install_data)


def test_disk_schema_only_skips_disk_checks(live_system, make_install, install_data):
    """
    Test that schema-only validation doesn't look at the disk, even with two "100%FREE" partitions.
    """
    install_data["disks"]["partitions"].update({"root": "100%FREE", "home": "100%FREE"})
    make_install(install_data, schema_only=True)

    live_system.disk_exists.assert_not_called()
    live_system.disk_usable_space.assert_not_called()


def test_disk_rejects_unknown_layout(make_install, install_data):
    """
    Test that only the standard and LVM layouts exist.
    """
    install_data["disks"]["layout"] = "btrfs"

    with pytest.raises(ValidationError):
        make_install(install_data, schema_only=True)


# ----------------------
# Tests - WifiConfig
# ----------------------


@pytest.fixture
def wifi_data(system_data):
    """
    Minimal config with Wi-Fi enabled.
    """
    system_data.setdefault("network", {})["wifi"] = {"enabled": True, "ssid": WIFI_SSID}
    return system_data


def test_wifi_valid(live_system, make_system, wifi_data):
    """
    Test that Wi-Fi passes with an SSID, the passphrase variable and a wireless interface.
    """
    live_system.env[WIFI_ENV_VAR] = WIFI_PASSPHRASE
    assert make_system(wifi_data).network.wifi.ssid == WIFI_SSID


@pytest.mark.parametrize("schema_only", [False, True])
@pytest.mark.parametrize("ssid", [None, ""])
def test_wifi_requires_ssid(live_system, make_system, wifi_data, schema_only, ssid):
    """
    Test that enabled Wi-Fi requires an SSID, in schema-only validation too.
    """
    live_system.env[WIFI_ENV_VAR] = WIFI_PASSPHRASE
    wifi_data["network"]["wifi"]["ssid"] = ssid

    with pytest.raises(ValidationError):
        make_system(wifi_data, schema_only=schema_only)


def test_wifi_requires_passphrase_env_var(make_system, wifi_data):
    """
    Test that enabled Wi-Fi without the passphrase variable fails, naming the variable.
    """
    with pytest.raises(ValidationError, match=f"'{WIFI_ENV_VAR}' to enable WiFi"):
        make_system(wifi_data)


def test_wifi_custom_env_var(live_system, make_system, wifi_data):
    """
    Test that a custom `passphrase_env_var` is the one checked.
    """
    wifi_data["network"]["wifi"]["passphrase_env_var"] = "MY_PSK"
    live_system.env["MY_PSK"] = WIFI_PASSPHRASE
    make_system(wifi_data)


def test_wifi_requires_interface(live_system, make_system, wifi_data):
    """
    Test that enabled Wi-Fi fails on a machine without a wireless interface.
    """
    live_system.env[WIFI_ENV_VAR] = WIFI_PASSPHRASE
    live_system.wifi_interface.return_value = None

    with pytest.raises(ValidationError, match="no wireless interface was detected"):
        make_system(wifi_data)


def test_wifi_schema_only_skips_live_checks(live_system, make_system, wifi_data):
    """
    Test that schema-only validation needs neither the passphrase variable nor an interface.
    """
    live_system.wifi_interface.return_value = None
    make_system(wifi_data, schema_only=True)
    live_system.wifi_interface.assert_not_called()


def test_wifi_disabled_skips_every_check(live_system, make_system, system_data):
    """
    Test that disabled Wi-Fi needs no SSID, variable or interface.
    """
    live_system.wifi_interface.return_value = None
    system_data.setdefault("network", {})["wifi"] = {"enabled": False}
    make_system(system_data)


# ----------------------
# Tests - NetworkConfig
# ----------------------


@pytest.mark.parametrize("field, value", [("hostname", "-bad"), ("domain", "bad domain")])
def test_network_rejects_invalid_names(make_system, system_data, field, value):
    """
    Test that the hostname and domain are validated.
    """
    system_data.setdefault("network", {})[field] = value

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data, schema_only=True)

    assert ("network", field) in _error_locations(exc_info)


# ----------------------
# Tests - UserConfig and SystemConfig
# ----------------------


def test_user_root_password_must_be_a_hash(make_system, system_data):
    """
    Test that the root password follows the same hash rule as the user's.
    """
    system_data["system"]["user"]["root_password"] = "toor"

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data, schema_only=True)

    assert ("system", "user", "root_password") in _error_locations(exc_info)


@pytest.mark.parametrize(
    "probe, field, message",
    [
        ("locale_exists", "locale", "Locale 'en_US.UTF-8' is not available"),
        ("timezone_exists", "time_region", "Time region 'Europe/Madrid' does not exist"),
        ("keymap_exists", "keymap", "Keymap 'us' is not available"),
    ],
)
def test_system_semantic_checks(live_system, make_system, system_data, probe, field, message):
    """
    Test that the locale, time region and keymap must exist on this machine.
    """
    getattr(live_system, probe).return_value = False

    with pytest.raises(ValidationError, match=message):
        make_system(system_data)


def test_system_semantic_checks_use_configured_values(live_system, make_system, system_data):
    """
    Test that the configured locale, time region and keymap are the ones checked.
    """
    system_data["system"].update({"locale": "es_ES.UTF-8", "time_region": "America/Bogota", "keymap": "es"})
    make_system(system_data)

    live_system.locale_exists.assert_called_once_with("es_ES.UTF-8")
    live_system.timezone_exists.assert_called_once_with("America/Bogota")
    live_system.keymap_exists.assert_called_once_with("es")


def test_system_schema_only_skips_semantic_checks(broken_system, make_system, system_data):
    """
    Test that schema-only validation doesn't check the locale, time region or keymap.
    """
    broken_system.disk_exists.return_value = True
    make_system(system_data, schema_only=True)
    broken_system.locale_exists.assert_not_called()


# ----------------------
# Tests - SSHConfig
# ----------------------


@pytest.mark.parametrize("schema_only", [False, True])
def test_ssh_enabled_requires_key(make_system, system_data, schema_only):
    """
    Test that SSH can't be enabled without a key to authorize, in schema-only validation too.
    """
    system_data["security"] = {"ssh": {"enabled": True}}

    with pytest.raises(ValidationError, match="no ssh_key was provided"):
        make_system(system_data, schema_only=schema_only)


def test_ssh_disabled_without_key(make_system, system_data):
    """
    Test that disabled SSH needs no key.
    """
    system_data["security"] = {"ssh": {"enabled": False}}
    make_system(system_data)


@pytest.mark.parametrize(
    "port, valid", [(1, True), (22, True), (65535, True), (0, False), (65536, False), (-22, False)]
)
def test_ssh_port_range(make_system, system_data, port, valid):
    """
    Test that the SSH port must be between 1 and 65535.
    """
    system_data["security"] = {"ssh": {"enabled": True, "ssh_key": SSH_KEY, "ssh_port": port}}

    if valid:
        assert make_system(system_data).security.ssh.ssh_port == port
    else:
        with pytest.raises(ValidationError):
            make_system(system_data)


@pytest.mark.parametrize(
    "value, expected",
    [
        (True, SSHPermitRootLoginEnum.YES),
        (False, SSHPermitRootLoginEnum.NO),
        (None, SSHPermitRootLoginEnum.NO),
        ("yes", SSHPermitRootLoginEnum.YES),
        ("no", SSHPermitRootLoginEnum.NO),
        ("prohibit-password", SSHPermitRootLoginEnum.PROHIBIT_PASSWORD),
    ],
)
def test_ssh_permit_root_login_coercion(make_system, system_data, value, expected):
    """
    Test that YAML booleans (`yes`/`no` parse as booleans) map to sshd's `yes`/`no`, and None to the default.
    """
    system_data["security"] = {"ssh": {"permit_root_login": value}}
    assert make_system(system_data).security.ssh.permit_root_login == expected


# ----------------------
# Tests - VideoDrivers
# ----------------------


@pytest.mark.parametrize("schema_only", [False, True])
@pytest.mark.parametrize("packages", [None, []])
def test_drivers_manual_requires_packages(make_system, system_data, schema_only, packages):
    """
    Test that manual mode needs a non-empty package list, in schema-only validation too.
    """
    system_data["packages"] = {"video_drivers": {"mode": "manual", "packages": packages}}

    with pytest.raises(ValidationError, match="no packages were provided"):
        make_system(system_data, schema_only=schema_only)


def test_drivers_manual_packages_checked(live_system, make_system, system_data):
    """
    Test that manual driver packages are checked against the repositories.
    """
    system_data["packages"] = {"video_drivers": {"mode": "manual", "packages": ["nvidia-open", "nvidia-utils"]}}
    make_system(system_data)
    live_system.packages_not_found.assert_called_once_with(["nvidia-open", "nvidia-utils"])


def test_drivers_manual_packages_missing(live_system, make_system, system_data):
    """
    Test that an unknown manual driver package fails under `packages.video_drivers`.
    """
    live_system.packages_not_found.return_value = ["nvidia-typo"]
    system_data["packages"] = {"video_drivers": {"mode": "manual", "packages": ["nvidia-typo"]}}

    with pytest.raises(ValidationError, match="nvidia-typo") as exc_info:
        make_system(system_data)

    assert ("packages", "video_drivers") in _error_locations(exc_info)


@pytest.mark.parametrize("mode", ["none", "auto"])
def test_drivers_packages_ignored_outside_manual(live_system, make_system, system_data, mode):
    """
    Test that the package list isn't checked when the mode ignores it.
    """
    system_data["packages"] = {"video_drivers": {"mode": mode, "packages": ["nvidia-typo"]}}
    make_system(system_data)
    live_system.packages_not_found.assert_not_called()


def test_drivers_manual_schema_only_skips_package_check(live_system, make_system, system_data):
    """
    Test that schema-only validation doesn't query pacman for manual drivers.
    """
    system_data["packages"] = {"video_drivers": {"mode": "manual", "packages": ["mesa"]}}
    make_system(system_data, schema_only=True)
    live_system.packages_not_found.assert_not_called()


@pytest.mark.parametrize(
    "gpus",
    [
        [("qemu", "")],
        [("amd", "")],
        [("intel", ""), ("nvidia", "TU104")],
        [("nvidia", "AD102")],
        [("nvidia", "")],  # Chip unknown: can't tell it's legacy
    ],
)
def test_drivers_auto_supported_gpus(live_system, make_system, system_data, gpus):
    """
    Test that auto mode accepts any detected GPU that isn't a legacy NVIDIA.
    """
    live_system.detect_gpus.return_value = gpus
    system_data["packages"] = {"video_drivers": {"mode": "auto"}}
    make_system(system_data)


def test_drivers_auto_no_gpu(live_system, make_system, system_data):
    """
    Test that auto mode fails when no GPU is detected, pointing to the manual and none modes.
    """
    live_system.detect_gpus.return_value = []
    system_data["packages"] = {"video_drivers": {"mode": "auto"}}

    with pytest.raises(ValidationError, match="No GPU detected"):
        make_system(system_data)


@pytest.mark.parametrize("chip", ["GP104", "GM204", "GK110", "GV100", "GF100", "GT200"])
def test_drivers_auto_legacy_nvidia(live_system, make_system, system_data, chip):
    """
    Test that auto mode refuses legacy NVIDIA GPUs, naming the chip.
    """
    live_system.detect_gpus.return_value = [("nvidia", chip)]
    system_data["packages"] = {"video_drivers": {"mode": "auto"}}

    with pytest.raises(ValidationError, match=f"Legacy NVIDIA GPU detected \\({chip}\\)"):
        make_system(system_data)


@pytest.mark.parametrize("mode", ["none", "manual"])
def test_drivers_detection_only_in_auto(live_system, make_system, system_data, mode):
    """
    Test that GPUs are only detected in auto mode.
    """
    system_data["packages"] = {"video_drivers": {"mode": mode, "packages": ["mesa"]}}
    make_system(system_data)
    live_system.detect_gpus.assert_not_called()


def test_drivers_auto_schema_only_skips_detection(live_system, make_system, system_data):
    """
    Test that schema-only validation doesn't detect GPUs.
    """
    live_system.detect_gpus.return_value = []
    system_data["packages"] = {"video_drivers": {"mode": "auto"}}
    make_system(system_data, schema_only=True)
    live_system.detect_gpus.assert_not_called()


# ----------------------
# Tests - PackagesConfig
# ----------------------


def test_extra_packages_checked(live_system, make_system, system_data):
    """
    Test that extra packages are checked against the repositories, all at once.
    """
    system_data["packages"] = {"extra": ["neovim", "base-devel"]}
    make_system(system_data)
    live_system.packages_not_found.assert_called_once_with(["neovim", "base-devel"])


def test_extra_packages_missing(live_system, make_system, system_data):
    """
    Test that an unknown extra package fails under `packages.extra`, naming it.
    """
    live_system.packages_not_found.return_value = ["neovm"]
    system_data["packages"] = {"extra": ["neovm"]}

    with pytest.raises(ValidationError, match="Not found in the official repositories: neovm") as exc_info:
        make_system(system_data)

    assert ("packages", "extra") in _error_locations(exc_info)


def test_extra_packages_without_sync_dbs(live_system, make_system, system_data):
    """
    Test that extra packages can't be checked without the sync databases.
    """
    live_system.pacman_sync_dbs_present.return_value = False
    system_data["packages"] = {"extra": ["neovim"]}

    with pytest.raises(ValidationError, match="pacman sync databases are missing"):
        make_system(system_data)


@pytest.mark.parametrize("extra", [None, []])
def test_extra_packages_empty_skips_pacman(live_system, make_system, system_data, extra):
    """
    Test that an empty extra list doesn't query pacman, so no sync databases are needed.
    """
    live_system.pacman_sync_dbs_present.return_value = False
    system_data["packages"] = {"extra": extra}
    make_system(system_data)
    live_system.packages_not_found.assert_not_called()


def test_extra_packages_schema_only_skips_pacman(live_system, make_system, system_data):
    """
    Test that schema-only validation doesn't query pacman for extra packages.
    """
    system_data["packages"] = {"extra": ["neovim"]}
    make_system(system_data, schema_only=True)
    live_system.packages_not_found.assert_not_called()


def test_extra_packages_bad_name_not_sent_to_pacman(live_system, make_system, system_data):
    """
    Test that a malformed name fails the schema without ever reaching pacman.
    """
    system_data["packages"] = {"extra": ["neovim", "Bad Name"]}

    with pytest.raises(ValidationError):
        make_system(system_data)
    live_system.packages_not_found.assert_not_called()


# ----------------------
# Tests - ExtrasConfig
# ----------------------


def test_extras_dotfiles_repo_must_be_https(make_system, system_data):
    """
    Test that the dotfiles repository must be an https URL.
    """
    system_data["extras"] = {"dotfiles_repo": "git@github.com:user/dotfiles.git"}

    with pytest.raises(ValidationError, match="must be an https:// URL"):
        make_system(system_data, schema_only=True)


# ----------------------
# Tests - MachineConfig
# ----------------------


@pytest.mark.parametrize("ref", ["main", "v1.0.1", "1234567", "0123", "1.0", "1e5", "true", "null", "0x1f"])
def test_machine_render_round_trips(tmp_path, ref):
    """
    Test that the rendered file loads back into the same model, even when the ref looks like another YAML type.
    """
    machine = MachineConfig(repo="https://example.com/config.git", ref=ref, host="laptop")
    path = tmp_path / "machine.yml"
    path.write_text(machine.render())

    assert load_spec_file(path, MachineConfig) == machine


def test_machine_render_layout():
    """
    Test that the file starts with its header comment and lists the fields in declaration order.
    """
    rendered = MachineConfig(repo="/root/config", ref="main", host="laptop").render()

    assert rendered.startswith("# Written by `keystone install`")
    assert rendered.endswith("repo: /root/config\nref: main\nhost: laptop\n")


@pytest.mark.parametrize("field", ["repo", "ref", "host"])
def test_machine_fields_required(field):
    """
    Test that every field is required and must not be empty.
    """
    data = {"repo": "/root/config", "ref": "main", "host": "laptop"}

    with pytest.raises(ValidationError):
        MachineConfig.model_validate({**data, field: ""})
    del data[field]
    with pytest.raises(ValidationError):
        MachineConfig.model_validate(data)


def test_machine_rejects_unknown_keys():
    """
    Test that a typo in a hand-edited file is rejected instead of ignored.
    """
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        MachineConfig.model_validate({"repo": "/root/config", "ref": "main", "host": "laptop", "hots": "x"})
