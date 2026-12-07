"""
Suite of tests for `load_config_file`.
"""

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from keystone.contract import Config, load_config_file
from keystone.exceptions import ConfigFileNotFound, InvalidYAMLConfigFile, UnreadableConfigFile
from tests.fixtures import VALID_CONFIG_FILE

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def write_config(tmp_path):
    """
    Write text to a config file in a temporary directory and return its path.
    """

    def _write(content: str) -> Path:
        path = tmp_path / "config.yml"
        path.write_text(content)
        return path

    return _write


# ----------------------
# Tests
# ----------------------


def test_load_valid_config(live_system):
    """
    Test that a valid YAML file loads into a `Config`.
    """
    config = load_config_file(VALID_CONFIG_FILE)

    assert isinstance(config, Config)
    assert config.disks.partitions.home == "100%FREE"


def test_load_runs_full_validation_by_default(live_system):
    """
    Test that the live-system checks run unless schema-only is requested.
    """
    live_system.disk_exists.return_value = False

    with pytest.raises(ValidationError, match="was not found on this machine"):
        load_config_file(VALID_CONFIG_FILE)


def test_load_schema_only(live_system):
    """
    Test that `schema_only=True` skips the live-system checks.
    """
    live_system.disk_exists.return_value = False

    load_config_file(VALID_CONFIG_FILE, schema_only=True)
    live_system.disk_exists.assert_not_called()


def test_load_missing_file(tmp_path):
    """
    Test that a missing file raises `ConfigFileNotFound`, naming it.
    """
    path = tmp_path / "missing.yml"

    with pytest.raises(ConfigFileNotFound, match=f"The file '{path}' does not exist"):
        load_config_file(path)


def test_load_directory(tmp_path):
    """
    Test that a path that can't be read as a file raises `UnreadableConfigFile`.
    """
    with pytest.raises(UnreadableConfigFile, match=f"Could not read '{tmp_path}': "):
        load_config_file(tmp_path)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_load_unreadable_file(write_config):
    """
    Test that a file without read permission raises `UnreadableConfigFile`.
    """
    path = write_config("disks: {}\n")
    path.chmod(0o000)

    with pytest.raises(UnreadableConfigFile, match="Permission denied"):
        load_config_file(path)


@pytest.mark.parametrize("content", ["disks: [unclosed\n", "key: value\n  bad: indent\n", "\tdisks: {}\n"])
def test_load_invalid_yaml(write_config, content):
    """
    Test that a file that isn't valid YAML raises `InvalidYAMLConfigFile`.
    """
    path = write_config(content)

    with pytest.raises(InvalidYAMLConfigFile, match="is not valid YAML"):
        load_config_file(path)


@pytest.mark.parametrize("content", ["", "\n", "# only a comment\n", "---\n"])
def test_load_empty_file(write_config, content):
    """
    Test that an empty file, or one with only comments, raises `InvalidYAMLConfigFile`.
    """
    path = write_config(content)

    with pytest.raises(InvalidYAMLConfigFile, match="is empty"):
        load_config_file(path)


@pytest.mark.parametrize(
    "content, type_name",
    [("- a\n- b\n", "list"), ("just a string\n", "str"), ("42\n", "int"), ("true\n", "bool")],
)
def test_load_non_mapping(write_config, content, type_name):
    """
    Test that a YAML document that isn't a mapping raises `InvalidYAMLConfigFile`, naming what was found.
    """
    path = write_config(content)

    with pytest.raises(InvalidYAMLConfigFile, match=f"must contain a YAML mapping, found {type_name}"):
        load_config_file(path)


def test_load_invalid_config(live_system, write_config):
    """
    Test that a mapping that doesn't match the contract raises a ValidationError.
    """
    path = write_config("disks: {}\nnetwork: {}\nsystem: {}\n")

    with pytest.raises(ValidationError):
        load_config_file(path, schema_only=True)


def test_load_never_executes_yaml_tags(write_config):
    """
    Test that YAML tags that would build Python objects are rejected (safe_load), not executed.
    """
    path = write_config("disks: !!python/object/apply:os.system ['true']\n")

    with pytest.raises(InvalidYAMLConfigFile):
        load_config_file(path)
