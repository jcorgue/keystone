"""
Suite of tests for the shared test fixtures: the mocked live system and the config builders.
"""

import pytest

from keystone import contract, plan, probe
from keystone.contract import Config

# ----------------------
# Tests
# ----------------------


def test_subprocess_is_blocked():
    """
    Test that a probe reaching `subprocess.run` fails the test instead of touching the real system.
    """
    with pytest.raises(AssertionError, match="Unexpected real subprocess call"):
        probe.disk_exists("/dev/vda")


@pytest.mark.parametrize(
    "module, name",
    [
        (contract, "disk_exists"),
        (contract, "packages_not_found"),
        (plan, "is_boot_efi"),
        (plan, "detect_gpus"),
    ],
)
def test_live_system_patches_probes_where_imported(live_system, module, name):
    """
    Test that `live_system` replaces the probes in the modules that import them.
    """
    assert getattr(module, name) is getattr(live_system, name)


def test_live_system_shares_mocks_between_modules(live_system):
    """
    Test that `contract` and `plan` see the same mock, so one tweak applies to both.
    """
    live_system.disk_usable_space.return_value = 1

    assert contract.disk_usable_space("/dev/vda", is_encrypted=False, is_lvm=False) == 1
    assert plan.disk_usable_space("/dev/vda", False, False) == 1


@pytest.mark.parametrize("value, expected", [("secret", "secret"), ("", None)])
def test_live_system_env_var_treats_empty_as_unset(live_system, value, expected):
    """
    Test that the mocked `env_var` mirrors `probe.env_var`: an empty value counts as unset.
    """
    live_system.env["SOME_VAR"] = value

    assert contract.env_var("SOME_VAR") == expected
    assert contract.env_var("MISSING_VAR") is None


def test_minimal_config_is_valid(make_config, minimal_data):
    """
    Test that the minimal config builder produces a config that passes full validation.
    """
    assert isinstance(make_config(minimal_data), Config)


def test_full_config_is_valid(secrets_env, make_config, full_data):
    """
    Test that the full config builder passes full validation once its secrets are set.
    """
    assert isinstance(make_config(full_data), Config)


def test_config_builders_return_fresh_data(minimal_data):
    """
    Test that mutating the data of one test can't leak into another.
    """
    from tests.fixtures import minimal_config_data

    minimal_data["disks"]["disk"] = "/dev/other"

    assert minimal_config_data()["disks"]["disk"] != "/dev/other"
