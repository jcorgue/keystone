"""
Suite of tests for the config models in `contract` and their validators.
"""

import json
from collections.abc import Callable

import pytest
from pydantic import ValidationError

from keystone.contract import (
    DesktopEnvEnum,
    DiskConfig,
    DriversModeEnum,
    LVMConfig,
    MachineConfig,
    PartitionLayoutEnum,
    ShellEnum,
    SSHPermitRootLoginEnum,
    load_spec_file,
)
from keystone.exceptions import (
    CheckSkipped,
    IgnoredDriverPackages,
    IgnoredRootSSHKey,
    ProbeFailed,
    UnableToHibernate,
    UnstableDiskName,
    VolumeGroupsUnreadable,
)
from tests.fixtures import (
    DISK,
    DISK_BY_ID,
    GIB,
    LUKS_ENV_VAR,
    LUKS_PASSPHRASE,
    MIB,
    ROOT_SSH_KEY,
    SSH_KEY,
    WIFI_ENV_VAR,
    WIFI_PASSPHRASE,
    WIFI_SSID,
    validation_errors,
    warnings_of,
)

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def broken_system(live_system):
    """
    Live system where every check fails: no disk, locale, timezone, keymap, Wi-Fi interface, GPU, sync DB or package,
    and the volume group name taken on another disk.
    """
    live_system.disk_exists.return_value = False
    live_system.disk_usable_space.return_value = 0
    live_system.locale_exists.return_value = False
    live_system.timezone_exists.return_value = False
    live_system.keymap_exists.return_value = False
    live_system.wifi_interface.return_value = None
    live_system.detect_gpus.return_value = []
    live_system.packages_not_found.return_value = ["anything"]
    live_system.list_volume_groups.return_value = {"vg0": {"/dev/sdb"}}
    return live_system


_PROBES = (
    "disk_stable_path",
    "disk_exists",
    "disk_usable_space",
    "locale_exists",
    "timezone_exists",
    "keymap_exists",
    "wifi_interface",
    "detect_gpus",
    "packages_not_found",
    "list_volume_groups",
)
"""Every live-system probe `contract` calls, as mocked by `live_system`."""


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

    assert install.disks.layout == PartitionLayoutEnum.LVM
    assert install.disks.encryption.enabled is False
    assert install.disks.encryption.passphrase_env_var == LUKS_ENV_VAR
    assert install.disks.lvm_config == LVMConfig()


def test_minimal_system_defaults(make_system, system_data):
    """
    Test that every optional key of `system.yml` falls back to its documented default, with the optional sections
    left out.
    """
    assert {"network", "security", "packages", "desktop"}.isdisjoint(system_data)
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
        "UTC",
        "us",
    )
    assert config.security.ssh.enabled is False
    assert config.security.ssh.ssh_port == 22
    assert config.security.ssh.permit_root_login == SSHPermitRootLoginEnum.NO
    assert config.packages.video_drivers.mode == DriversModeEnum.NONE
    assert config.packages.install_paru is False
    assert config.packages.extra == []
    assert config.desktop.environment == DesktopEnvEnum.NONE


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
        ("system", ("desktop",)),
        ("system", ("desktop", "environment")),
        # The mode falls back to none, so the full config's driver packages are ignored, with a warning
        pytest.param(
            "system",
            ("packages", "video_drivers", "mode"),
            marks=pytest.mark.filterwarnings("ignore::keystone.exceptions.IgnoredDriverPackages"),
        ),
        ("system", ("packages", "extra")),
        # Root login falls back to no, so the full config's root key is ignored, with a warning
        pytest.param(
            "system",
            ("security", "ssh", "permit_root_login"),
            marks=pytest.mark.filterwarnings("ignore::keystone.exceptions.IgnoredRootSSHKey"),
        ),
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
        ("system", ("extras",)),  # Not a section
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

    with pytest.raises(ValidationError) as exc_info:
        make(data, schema_only=True)

    assert [(loc, error_type) for loc, error_type, _ in validation_errors(exc_info.value)] == [
        (path, "extra_forbidden")
    ]


# ----------------------
# Tests - schema_only
# ----------------------


@pytest.mark.parametrize("video_drivers", [{"mode": "manual", "packages": ["mesa"]}, {"mode": "auto"}])
def test_schema_only_skips_every_live_check(
    broken_system, make_install, make_system, full_install, full_system, video_drivers
):
    """
    Test that schema-only validation passes on a machine where every live check fails, without secrets set, and
    never asks the machine anything: encryption, disk, locale, time region, keymap, Wi-Fi, video drivers (manual
    packages and `auto` detection) and extra packages.
    """
    full_system["packages"]["video_drivers"] = video_drivers

    make_install(full_install, schema_only=True)
    make_system(full_system, schema_only=True)

    for probe in _PROBES:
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

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data, schema_only=True)

    assert validation_errors(exc_info.value) == [(("system", "user", "password"), "password_not_hashed", None)]


# ----------------------
# Tests - Passphrases from environment variables
# ----------------------


_PASSPHRASES = pytest.mark.parametrize(
    "kind, path, section, env_var, passphrase, feature",
    [
        pytest.param(
            "install",
            ("disks", "encryption"),
            {"enabled": True},
            LUKS_ENV_VAR,
            LUKS_PASSPHRASE,
            "encryption",
            id="luks",
        ),
        pytest.param(
            "system",
            ("network", "wifi"),
            {"enabled": True, "ssid": WIFI_SSID},
            WIFI_ENV_VAR,
            WIFI_PASSPHRASE,
            "WiFi",
            id="wifi",
        ),
    ],
)
"""The two features whose passphrase comes from an environment variable (ADR-0005), and how each one names it."""


def _with_section(request: pytest.FixtureRequest, kind: str, path: tuple[str, str], section: dict) -> tuple:
    """
    Return the factory and minimal data of one host file, with `section` set at `path`.
    """
    make, data = _spec_fixtures(request, kind)
    data.setdefault(path[0], {})[path[1]] = dict(section)
    return make, data


@_PASSPHRASES
def test_passphrase_env_var_required(request, kind, path, section, env_var, passphrase, feature):
    """
    Test that enabling the feature without its passphrase variable fails, naming the variable.
    """
    make, data = _with_section(request, kind, path, section)

    with pytest.raises(ValidationError) as exc_info:
        make(data)

    assert validation_errors(exc_info.value) == [(path, "env_var_unset", {"name": env_var, "feature": feature})]


@_PASSPHRASES
def test_passphrase_env_var_set(live_system, request, kind, path, section, env_var, passphrase, feature):
    """
    Test that the feature passes once its passphrase variable is set.
    """
    live_system.env[env_var] = passphrase
    make, data = _with_section(request, kind, path, section)

    make(data)


@_PASSPHRASES
def test_passphrase_custom_env_var(live_system, request, kind, path, section, env_var, passphrase, feature):
    """
    Test that a custom `passphrase_env_var` is the one checked: the default variable doesn't count.
    """
    live_system.env[env_var] = passphrase
    make, data = _with_section(request, kind, path, {**section, "passphrase_env_var": "MY_PASSPHRASE"})

    with pytest.raises(ValidationError) as exc_info:
        make(data)
    assert validation_errors(exc_info.value) == [(path, "env_var_unset", {"name": "MY_PASSPHRASE", "feature": feature})]

    live_system.env["MY_PASSPHRASE"] = passphrase
    make(data)


@_PASSPHRASES
def test_passphrase_empty_env_var_counts_as_unset(
    live_system, request, kind, path, section, env_var, passphrase, feature
):
    """
    Test that an empty passphrase variable is rejected like an unset one.
    """
    live_system.env[env_var] = ""
    make, data = _with_section(request, kind, path, section)

    with pytest.raises(ValidationError) as exc_info:
        make(data)

    assert validation_errors(exc_info.value) == [(path, "env_var_unset", {"name": env_var, "feature": feature})]


# ----------------------
# Tests - EncryptionConfig
# ----------------------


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
    assert (lvm.vg_name, lvm.lv_root_name, lvm.lv_swap_name, lvm.lv_home_name, lvm.lv_var_name) == (
        "vg0",
        "lv_root",
        "lv_swap",
        "lv_home",
        "lv_var",
    )


@pytest.mark.parametrize("partition, expected", [("root", "r"), ("swap", "s"), ("home", "h"), ("var", "v")])
def test_lvm_config_get_lv_name(partition, expected):
    """
    Test that `get_lv_name` returns the configured LV name of each LVM partition.
    """
    lvm = LVMConfig(lv_root_name="r", lv_swap_name="s", lv_home_name="h", lv_var_name="v")
    assert lvm.get_lv_name(partition) == expected


@pytest.mark.parametrize("partition", ["boot", "lvm_pv", ""])
def test_lvm_config_get_lv_name_unknown_partition(partition):
    """
    Test that partitions outside the VG have no LV name.
    """
    with pytest.raises(KeyError, match="has no configured LV name"):
        LVMConfig().get_lv_name(partition)


@pytest.mark.parametrize("field", ["vg_name", "lv_root_name", "lv_swap_name", "lv_home_name", "lv_var_name"])
def test_lvm_config_rejects_invalid_names(make_install, install_data, field):
    """
    Test that every LVM name is checked against lvm(8) rules.
    """
    install_data["disks"]["lvm_config"] = {field: "snapshot"}

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data, schema_only=True)

    assert ("disks", "lvm_config", field) in _error_locations(exc_info)


@pytest.mark.parametrize("schema_only", [False, True])
@pytest.mark.parametrize(
    "names, fields",
    [
        ({"lv_home_name": "lv_root"}, ("lv_root_name", "lv_home_name")),
        ({"lv_home_name": "data", "lv_var_name": "data"}, ("lv_home_name", "lv_var_name")),
        ({"lv_home_name": "lv_var", "lv_root_name": "lv_var"}, ("lv_root_name", "lv_home_name", "lv_var_name")),
    ],
)
def test_lvm_config_rejects_duplicate_lv_names(
    make_install: Callable, install_data: dict, names: dict[str, str], fields: tuple[str, ...], schema_only: bool
) -> None:
    """Report every field sharing an LV name, including fields that took their default."""
    install_data["disks"]["lvm_config"] = names

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data, schema_only=schema_only)

    assert validation_errors(exc_info.value) == [
        (
            ("disks", "lvm_config"),
            "duplicate_lv_name",
            {"name": next(iter(names.values())), "fields": ", ".join(fields)},
        )
    ]


def test_lvm_config_allows_vg_and_lv_to_share_a_name() -> None:
    """The volume group has its own namespace."""
    lvm = LVMConfig(vg_name="data", lv_root_name="data")
    assert lvm.vg_name == lvm.lv_root_name


# ----------------------
# Tests - DiskConfig
# ----------------------


def test_disk_not_found(live_system, make_install, install_data):
    """
    Test that a disk missing on this machine fails, naming it.
    """
    live_system.disk_exists.return_value = False

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data)

    assert validation_errors(exc_info.value) == [(("disks",), "disk_not_found", {"disk": DISK})]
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

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data)

    assert validation_errors(exc_info.value) == [
        (("disks",), "disk_too_small", {"disk": DISK, "requested": "40.5 GiB", "available": "40 GiB"})
    ]


def test_disk_counts_every_fixed_partition(live_system, make_install, install_data):
    """
    Test that swap, var and home count towards the requested total.
    """
    live_system.disk_usable_space.return_value = 60 * GIB
    install_data["disks"]["partitions"].update({"boot": "1 GiB", "swap": "4 GiB", "var": "5 GiB", "home": "11 GiB"})

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data)

    assert validation_errors(exc_info.value) == [
        (("disks",), "disk_too_small", {"disk": DISK, "requested": "61 GiB", "available": "60 GiB"})
    ]


@pytest.mark.parametrize("partition", ["swap", "root", "var", "home"])
def test_disk_rest_of_disk_partition(live_system, make_install, install_data, partition):
    """
    Test that any partition can take the rest of the disk, which is excluded from the requested total.
    """
    install_data["disks"]["partitions"][partition] = "100%FREE"
    if partition != "root":
        install_data["disks"]["partitions"]["root"] = "40 GiB"
    make_install(install_data)


@pytest.mark.parametrize("schema_only", [False, True])
def test_disk_rest_of_disk_only_once(make_install, install_data, schema_only):
    """
    Test that two partitions can't both take the rest of the disk, in schema-only validation too: the rule doesn't
    depend on the machine.
    """
    install_data["disks"]["partitions"].update({"root": "100%FREE", "home": "100%FREE"})

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data, schema_only=schema_only)

    assert (("disks", "partitions"), "several_rest_of_disk", {"keyword": "100%FREE"}) in validation_errors(
        exc_info.value
    )


@pytest.mark.parametrize(
    "partition, minimum, minimum_text, short_text",
    [
        ("boot", 512 * MIB, "512 MiB", "511 MiB"),
        ("swap", 512 * MIB, "512 MiB", "511 MiB"),
        ("root", 10 * GIB, "10 GiB", "9.99 GiB"),
        ("var", 2 * GIB, "2 GiB", "1.99 GiB"),
        ("home", 1 * GIB, "1 GiB", "1023 MiB"),
    ],
)
def test_disk_rest_of_disk_minimum(
    live_system, make_install, install_data, partition, minimum, minimum_text, short_text
):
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
    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data)

    assert validation_errors(exc_info.value) == [
        (
            ("disks",),
            "rest_of_disk_too_small",
            {"disk": DISK, "partition": partition, "minimum": minimum_text, "left": short_text},
        )
    ]


@pytest.mark.parametrize(
    "volume_groups",
    [
        {},
        {"vg0": {DISK}},  # Wiped by the install
        {"data": {"/dev/sdb"}},  # Another name
    ],
)
def test_vg_name_free(live_system, make_install, install_data, volume_groups):
    """
    Test that the volume group name is accepted when no other disk holds a volume group with it.
    """
    live_system.list_volume_groups.return_value = volume_groups
    make_install(install_data)


@pytest.mark.parametrize(
    "volume_groups, disks",
    [
        ({"vg0": {"/dev/sdb"}}, "/dev/sdb"),
        ({"vg0": {"/dev/sdc", "/dev/sdb"}}, "/dev/sdb, /dev/sdc"),  # Spans several other disks
    ],
)
def test_vg_name_taken_on_another_disk(live_system, make_install, install_data, volume_groups, disks):
    """
    Test that a volume group name held on another disk fails, naming those disks.
    """
    live_system.list_volume_groups.return_value = volume_groups

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data)

    assert validation_errors(exc_info.value) == [(("disks",), "vg_name_taken", {"vg": "vg0", "other_disks": disks})]


def test_vg_name_not_checked_without_lvm(live_system, make_install, install_data):
    """
    Test that the standard layout, which creates no volume group, accepts a volume group with the configured name on
    another disk.
    """
    install_data["disks"]["layout"] = "standard"
    live_system.list_volume_groups.return_value = {"vg0": {"/dev/sdb"}}

    make_install(install_data)


@pytest.mark.parametrize("layout", ["standard", "lvm"])
@pytest.mark.parametrize(
    "volume_groups, disks",
    [
        ({"data": {DISK, "/dev/sdb"}}, "/dev/sdb"),
        ({"data": {DISK, "/dev/sdc", "/dev/sdb"}}, "/dev/sdb, /dev/sdc"),
    ],
)
def test_vg_shared_with_another_disk(live_system, make_install, install_data, layout, volume_groups, disks):
    """
    Test that a volume group spanning the target disk and other disks fails in every layout, naming those disks.
    """
    install_data["disks"]["layout"] = layout
    live_system.list_volume_groups.return_value = volume_groups

    with pytest.raises(ValidationError) as exc_info:
        make_install(install_data)

    assert validation_errors(exc_info.value) == [
        (("disks",), "vg_spans_disks", {"vg": "data", "disk": DISK, "other_disks": disks})
    ]


@pytest.mark.parametrize("layout", ["standard", "lvm"])
def test_vg_only_on_target_disk(live_system, make_install, install_data, layout):
    """
    Test that volume groups only on the target disk, which the install wipes, are accepted in every layout.
    """
    install_data["disks"]["layout"] = layout
    live_system.list_volume_groups.return_value = {"vg0": {DISK}, "data": {DISK}}

    make_install(install_data)


@pytest.mark.parametrize("layout", ["standard", "lvm"])
def test_vg_shared_with_another_disk_given_by_link(live_system, make_install, disk_by_id, layout):
    """
    Test that a volume group spanning the target disk and another one fails when the disk is given by a link too:
    `pvs` reports the kernel's path, and the error names the disk as the config does.
    """
    disk_by_id["disks"]["layout"] = layout
    live_system.list_volume_groups.return_value = {"data": {DISK, "/dev/sdb"}}

    with pytest.raises(ValidationError) as exc_info:
        make_install(disk_by_id)

    assert validation_errors(exc_info.value) == [
        (("disks",), "vg_spans_disks", {"vg": "data", "disk": DISK_BY_ID, "other_disks": "/dev/sdb"})
    ]


def test_vg_only_on_target_disk_given_by_link(live_system, make_install, disk_by_id):
    """
    Test that a volume group with the configured name only on the target disk, given by a link, isn't taken for one on
    another disk.
    """
    live_system.list_volume_groups.return_value = {"vg0": {DISK}}
    make_install(disk_by_id)


def test_vg_name_unreadable_volume_groups(live_system, make_install, install_data):
    """
    Test that failing to list the volume groups stops validation with that error instead of skipping the check.
    """
    live_system.list_volume_groups.side_effect = VolumeGroupsUnreadable(["pvs"], 5, "Permission denied")

    with pytest.raises(VolumeGroupsUnreadable):
        make_install(install_data)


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


@pytest.mark.parametrize("schema_only", [False, True])
@pytest.mark.parametrize(
    "ssid, location, error_type",
    [
        (None, ("network", "wifi"), "wifi_without_ssid"),
        ("", ("network", "wifi", "ssid"), "string_pattern_mismatch"),  # An SSID has 1 to 32 characters
    ],
)
def test_wifi_requires_ssid(live_system, make_system, wifi_data, schema_only, ssid, location, error_type):
    """
    Test that enabled Wi-Fi requires an SSID, in schema-only validation too.
    """
    live_system.env[WIFI_ENV_VAR] = WIFI_PASSPHRASE
    wifi_data["network"]["wifi"]["ssid"] = ssid

    with pytest.raises(ValidationError) as exc_info:
        make_system(wifi_data, schema_only=schema_only)

    ((error_location, error, _),) = validation_errors(exc_info.value)
    assert (error_location, error) == (location, error_type)


def test_wifi_requires_interface(live_system, make_system, wifi_data):
    """
    Test that enabled Wi-Fi fails on a machine without a wireless interface.
    """
    live_system.env[WIFI_ENV_VAR] = WIFI_PASSPHRASE
    live_system.wifi_interface.return_value = None

    with pytest.raises(ValidationError) as exc_info:
        make_system(wifi_data)

    assert validation_errors(exc_info.value) == [(("network", "wifi"), "no_wifi_interface", None)]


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
    "probe, field, value",
    [
        ("locale_exists", "locale", "en_US.UTF-8"),
        ("timezone_exists", "time_region", "UTC"),
        ("keymap_exists", "keymap", "us"),
    ],
)
def test_system_semantic_checks(live_system, make_system, system_data, probe, field, value):
    """
    Test that the locale, time region and keymap must exist on this machine.
    """
    getattr(live_system, probe).return_value = False

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data)

    assert validation_errors(exc_info.value) == [(("system",), f"{field}_not_found", {field: value})]


def test_system_semantic_checks_use_configured_values(live_system, make_system, system_data):
    """
    Test that the configured locale, time region and keymap are the ones checked.
    """
    system_data["system"].update({"locale": "es_ES.UTF-8", "time_region": "America/Bogota", "keymap": "es"})
    make_system(system_data)

    live_system.locale_exists.assert_called_once_with("es_ES.UTF-8")
    live_system.timezone_exists.assert_called_once_with("America/Bogota")
    live_system.keymap_exists.assert_called_once_with("es")


# ----------------------
# Tests - SSHConfig
# ----------------------


@pytest.mark.parametrize("schema_only", [False, True])
def test_ssh_enabled_requires_key(make_system, system_data, schema_only):
    """
    Test that SSH can't be enabled without a key to authorize, in schema-only validation too.
    """
    system_data["security"] = {"ssh": {"enabled": True}}

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data, schema_only=schema_only)

    assert validation_errors(exc_info.value) == [(("security", "ssh"), "ssh_without_key", None)]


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
        (False, SSHPermitRootLoginEnum.NO),
        (None, SSHPermitRootLoginEnum.NO),
        ("no", SSHPermitRootLoginEnum.NO),
        ("prohibit-password", SSHPermitRootLoginEnum.PROHIBIT_PASSWORD),
    ],
)
def test_ssh_permit_root_login_coercion(make_system, system_data, value, expected):
    """
    Test that `false` (an unquoted `no` in YAML) maps to sshd's `no`, and None to the default.
    """
    system_data["security"] = {"ssh": {"permit_root_login": value}}
    assert make_system(system_data).security.ssh.permit_root_login == expected


@pytest.mark.parametrize("value", [True, "yes"])
def test_ssh_permit_root_login_rejects_yes(make_system, system_data, value):
    """
    Test that `yes` (or an unquoted `yes`, a boolean in YAML) is rejected: with password authentication off, it would
    let root in exactly like `prohibit-password`.
    """
    system_data["security"] = {"ssh": {"permit_root_login": value}}

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data)

    assert [(loc, type_) for loc, type_, _ in validation_errors(exc_info.value)] == [
        (("security", "ssh", "permit_root_login"), "enum")
    ]


@pytest.mark.parametrize("schema_only", [False, True])
def test_ssh_root_login_requires_root_key(make_system, system_data, schema_only):
    """
    Test that SSH can't let root in without a key of its own, in schema-only validation too.
    """
    system_data["security"] = {"ssh": {"enabled": True, "ssh_key": SSH_KEY, "permit_root_login": "prohibit-password"}}

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data, schema_only=schema_only)

    assert validation_errors(exc_info.value) == [(("security", "ssh"), "ssh_root_without_key", None)]


def test_ssh_root_login_with_root_key(make_system, system_data):
    """
    Test that root login over SSH is valid with a key for root.
    """
    system_data["security"] = {
        "ssh": {
            "enabled": True,
            "ssh_key": SSH_KEY,
            "permit_root_login": "prohibit-password",
            "ssh_root_key": ROOT_SSH_KEY,
        }
    }

    assert make_system(system_data).security.ssh.ssh_root_key == ROOT_SSH_KEY


def test_ssh_disabled_ignores_root_login(make_system, system_data):
    """
    Test that root login needs no key while SSH is disabled: nothing lets root in.
    """
    system_data["security"] = {"ssh": {"enabled": False, "permit_root_login": "prohibit-password"}}
    make_system(system_data)


@pytest.mark.parametrize("schema_only", [False, True])
def test_root_key_ignored_without_root_login(make_system, system_data, schema_only):
    """
    Test that a root key while root can't log in is valid, with a warning that it won't be installed, in schema-only
    validation too.
    """
    system_data["security"] = {"ssh": {"enabled": True, "ssh_key": SSH_KEY, "ssh_root_key": ROOT_SSH_KEY}}

    with pytest.warns(IgnoredRootSSHKey):
        make_system(system_data, schema_only=schema_only)


# ----------------------
# Tests - Package lists
# ----------------------


_PACKAGE_LISTS = pytest.mark.parametrize(
    "packages, location",
    [
        pytest.param(
            lambda names: {"video_drivers": {"mode": "manual", "packages": names}},
            ("packages", "video_drivers"),
            id="manual-drivers",
        ),
        pytest.param(lambda names: {"extra": names}, ("packages", "extra"), id="extra"),
    ],
)
"""The two package lists checked against the repositories: given the names, the `packages` section that sets them,
and where their errors are reported."""


@_PACKAGE_LISTS
def test_package_list_checked(live_system, make_system, system_data, packages, location):
    """
    Test that a package list is checked against the repositories, all at once.
    """
    system_data["packages"] = packages(["neovim", "base-devel"])
    make_system(system_data)
    live_system.packages_not_found.assert_called_once_with(["neovim", "base-devel"])


@_PACKAGE_LISTS
def test_package_list_missing(live_system, make_system, system_data, packages, location):
    """
    Test that an unknown package fails under its own list, naming it.
    """
    live_system.packages_not_found.return_value = ["neovm"]
    system_data["packages"] = packages(["neovm"])

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data)

    assert validation_errors(exc_info.value) == [(location, "packages_not_found", {"packages": "neovm"})]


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

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data, schema_only=schema_only)

    assert validation_errors(exc_info.value) == [
        (("packages", "video_drivers"), "manual_drivers_without_packages", None)
    ]


@pytest.mark.parametrize("mode", ["none", "auto"])
def test_drivers_packages_ignored_outside_manual(live_system, make_system, system_data, mode):
    """
    Test that the package list isn't checked when the mode ignores it, and that a warning says it is ignored, in
    schema-only validation too.
    """
    system_data["packages"] = {"video_drivers": {"mode": mode, "packages": ["nvidia-typo"]}}

    for schema_only in (False, True):
        with pytest.warns(IgnoredDriverPackages) as record:
            make_system(system_data, schema_only=schema_only)
        assert [(w.mode, w.packages) for w in warnings_of(record, IgnoredDriverPackages)] == [(mode, ["nvidia-typo"])]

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

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data)

    assert validation_errors(exc_info.value) == [(("packages", "video_drivers"), "no_gpu_detected", None)]


@pytest.mark.parametrize("chip", ["GP104", "GM204", "GK110", "GV100", "GF100", "GT200"])
def test_drivers_auto_legacy_nvidia(live_system, make_system, system_data, chip):
    """
    Test that auto mode refuses legacy NVIDIA GPUs, naming the chip.
    """
    live_system.detect_gpus.return_value = [("nvidia", chip)]
    system_data["packages"] = {"video_drivers": {"mode": "auto"}}

    with pytest.raises(ValidationError) as exc_info:
        make_system(system_data)

    assert validation_errors(exc_info.value) == [(("packages", "video_drivers"), "legacy_nvidia_gpu", {"chip": chip})]


@pytest.mark.parametrize("video_drivers", [{"mode": "none"}, {"mode": "manual", "packages": ["mesa"]}])
def test_drivers_detection_only_in_auto(live_system, make_system, system_data, video_drivers):
    """
    Test that GPUs are only detected in auto mode.
    """
    system_data["packages"] = {"video_drivers": video_drivers}
    make_system(system_data)
    live_system.detect_gpus.assert_not_called()


# ----------------------
# Tests - PackagesConfig
# ----------------------


@pytest.mark.parametrize("extra", [None, []])
def test_extra_packages_empty_skips_pacman(live_system, make_system, system_data, extra):
    """
    Test that an empty extra list doesn't query pacman.
    """
    system_data["packages"] = {"extra": extra}
    make_system(system_data)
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
    with pytest.raises(ValidationError) as exc_info:
        MachineConfig.model_validate({"repo": "/root/config", "ref": "main", "host": "laptop", "hots": "x"})

    assert [(loc, error_type) for loc, error_type, _ in validation_errors(exc_info.value)] == [
        (("hots",), "extra_forbidden")
    ]


# ----------------------
# Tests - InstallSpec.snapshot
# ----------------------


def test_snapshot_leaves_out_only_the_disk(make_install, full_install):
    """
    Test that the snapshot of the LVM layout holds every disk setting but `disks.disk`, which is compared by identity
    instead, and the passphrase variable, which only `install` reads.
    """
    snapshot = make_install(full_install, schema_only=True).snapshot()

    assert set(snapshot["disks"]) == set(DiskConfig.model_fields) - {"disk"}
    assert snapshot["disks"]["encryption"] == {"enabled": True}


def test_snapshot_without_lvm_leaves_out_lvm_config(make_install, install_data):
    """
    Test that outside the LVM layout the snapshot has no `lvm_config`, which creates nothing there.
    """
    install_data["disks"]["layout"] = "standard"
    snapshot = make_install(install_data, schema_only=True).snapshot()

    assert "lvm_config" not in snapshot["disks"]


@pytest.mark.parametrize(
    "path, value",
    [
        (("encryption", "passphrase_env_var"), "MY_LUKS_PASSPHRASE"),
        (("lvm_config", "vg_name"), "other"),
        (("disk",), DISK_BY_ID),
    ],
    ids=["passphrase-variable", "lvm-config-without-lvm", "disk-path"],
)
def test_snapshot_ignores_what_doesnt_shape_the_system(make_install, install_data, path, value):
    """
    Test that changing a setting that doesn't shape the installed system leaves the snapshot as it was. The layout is
    standard, where `lvm_config` creates nothing.
    """
    install_data["disks"]["layout"] = "standard"
    before = make_install(install_data, schema_only=True).snapshot()
    *parents, key = path
    section = install_data["disks"]
    for parent in parents:
        section = section.setdefault(parent, {})
    section[key] = value

    assert make_install(install_data, schema_only=True).snapshot() == before


def test_snapshot_includes_defaults(make_install, install_data):
    """
    Test that the snapshot is normalized: written back as the config, defaults spelled out, it gives the same snapshot,
    so a field left out and the same field set to its default compare equal.
    """
    snapshot = make_install(install_data, schema_only=True).snapshot()
    explicit = {"disks": {"disk": DISK, **snapshot["disks"]}}

    assert snapshot["disks"]["encryption"] == {"enabled": False}
    assert make_install(explicit, schema_only=True).snapshot() == snapshot


def test_snapshot_is_json_data(make_install, full_install):
    """
    Test that the snapshot is plain JSON data, enums as their values, so the state stores and compares it as is.
    """
    snapshot = make_install(full_install, schema_only=True).snapshot()

    assert json.loads(json.dumps(snapshot)) == snapshot
    assert type(snapshot["disks"]["layout"]) is str


@pytest.mark.parametrize(
    "section, key, value",
    [
        ("partitions", "root", "50 GiB"),
        ("lvm_config", "vg_name", "other"),  # The LVM layout, the default, creates the volume group
        ("encryption", "enabled", True),
    ],
)
def test_snapshot_changes_with_the_install_config(make_install, install_data, section, key, value):
    """
    Test that a change to an install setting shows in the snapshot, so `apply` can refuse it.
    """
    before = make_install(install_data, schema_only=True).snapshot()
    install_data["disks"].setdefault(section, {})[key] = value
    after = make_install(install_data, schema_only=True).snapshot()

    assert after["disks"][section][key] == value
    assert after != before


@pytest.mark.parametrize("before, after", [("standard", "lvm"), ("lvm", "standard")])
def test_snapshot_changes_with_the_layout(make_install, install_data, before, after):
    """
    Test that switching the layout either way changes the snapshot, though `lvm_config` only shows in one of them.
    """
    install_data["disks"]["layout"] = before
    old = make_install(install_data, schema_only=True).snapshot()
    install_data["disks"]["layout"] = after

    assert make_install(install_data, schema_only=True).snapshot()["disks"]["layout"] != old["disks"]["layout"]


# ----------------------
# Tests - Warnings
# ----------------------


@pytest.mark.parametrize(
    "layout, encrypted, swap",
    [
        ("standard", True, "4 GiB"),
        pytest.param("standard", True, None, id="no-swap"),  # Nothing to resume from in any layout
        ("standard", False, "4 GiB"),
        ("lvm", True, "4 GiB"),  # Swap is a logical volume in the container the initramfs unlocks
    ],
)
def test_hibernation_warning(make_install, install_data, layout, encrypted, swap):
    """
    Test that only the standard layout with encryption and swap warns that it can't hibernate, in schema-only
    validation, as the config alone decides it. Any other config warns nothing: an unexpected warning fails the test.
    """
    install_data["disks"].update({"layout": layout, "encryption": {"enabled": encrypted}})
    install_data["disks"]["partitions"]["swap"] = swap

    if (layout, encrypted, swap) == ("standard", True, "4 GiB"):
        with pytest.warns(UnableToHibernate):
            make_install(install_data, schema_only=True)
    else:
        make_install(install_data, schema_only=True)


@pytest.mark.parametrize("disk", ["/dev/vda", "/dev/disk/by-diskseq/12"])
def test_unstable_disk_name_warning(live_system, make_install, install_data, disk):
    """
    Test that a disk not given by a by-id or by-path link warns, offering the stable link of the same disk.
    """
    install_data["disks"]["disk"] = disk
    live_system.disk_stable_path.return_value = DISK_BY_ID

    with pytest.warns(UnstableDiskName) as record:
        make_install(install_data)

    assert [(w.disk, w.stable_path) for w in warnings_of(record, UnstableDiskName)] == [(disk, DISK_BY_ID)]
    live_system.disk_stable_path.assert_called_once_with(disk)


def test_unstable_disk_name_without_stable_link(live_system, make_install, install_data):
    """
    Test that a disk udev made no stable link for doesn't warn: there is no better name to offer. An unexpected
    warning fails the test.
    """
    live_system.disk_stable_path.return_value = None
    make_install(install_data)


@pytest.mark.parametrize("disk", [DISK_BY_ID, "/dev/disk/by-path/pci-0000:00:04.0"])
def test_stable_disk_name_not_checked(live_system, make_install, install_data, disk):
    """
    Test that a disk given by a by-id or by-path link neither warns nor looks for another link.
    """
    install_data["disks"]["disk"] = disk
    make_install(install_data)

    live_system.disk_stable_path.assert_not_called()


def _wifi_enabled(data: dict) -> None:
    data.setdefault("network", {})["wifi"] = {"enabled": True, "ssid": WIFI_SSID}


def _auto_drivers(data: dict) -> None:
    data["packages"] = {"video_drivers": {"mode": "auto"}}


def _extra_packages(data: dict) -> None:
    data["packages"] = {"extra": ["neovim"]}


_PROBE_CHECKS = pytest.mark.parametrize(
    "kind, probe, setup",
    [
        ("install", "disk_exists", None),
        ("install", "disk_usable_space", None),
        ("install", "list_volume_groups", None),
        ("system", "wifi_interface", _wifi_enabled),
        ("system", "keymap_exists", None),
        ("system", "detect_gpus", _auto_drivers),
        ("system", "packages_not_found", _extra_packages),
    ],
)
"""Every check that runs a probe that can fail: the host file it validates, the probe, and how to make the config
reach it."""


@_PROBE_CHECKS
def test_probe_failure_skips_the_check_with_a_warning(secrets_env, request, kind, probe, setup):
    """
    Test that, when validation asks for it (`validate`), a probe that fails skips its check with a warning carrying
    the failure, and the config is still accepted.
    """
    make, data = _spec_fixtures(request, kind)
    if setup:
        setup(data)
    failure = ProbeFailed([probe], 1, "boom")
    getattr(secrets_env, probe).side_effect = failure

    with pytest.warns(CheckSkipped) as record:
        make(data, warn_unchecked=True)

    assert [w.error for w in warnings_of(record, CheckSkipped)] == [failure]


@_PROBE_CHECKS
def test_probe_failure_stops_full_validation(secrets_env, request, kind, probe, setup):
    """
    Test that without the warning (`install`), a probe that fails stops validation with its failure.
    """
    make, data = _spec_fixtures(request, kind)
    if setup:
        setup(data)
    failure = ProbeFailed([probe], 1, "boom")
    getattr(secrets_env, probe).side_effect = failure

    with pytest.raises(ProbeFailed) as exc_info:
        make(data)

    assert exc_info.value is failure


def test_skipped_disk_check_reads_nothing_else(live_system, make_install, install_data):
    """
    Test that once a probe of the disk check fails, the check stops there: it doesn't go on to size a disk it
    couldn't find.
    """
    live_system.disk_exists.side_effect = ProbeFailed(["lsblk"], 1, "boom")

    with pytest.warns(CheckSkipped):
        make_install(install_data, warn_unchecked=True)

    live_system.disk_usable_space.assert_not_called()
