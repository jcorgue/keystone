"""
Suite of tests for `load_spec_file`.
"""

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from keystone.contract import InstallSpec, SystemSpec, load_spec_file
from keystone.exceptions import ConfigFileNotFound, InvalidYAMLConfigFile, UnreadableConfigFile
from tests.fixtures import VALID_INSTALL_FILE, VALID_SYSTEM_FILE

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def write_config(tmp_path):
    """
    Write text to a config file in a temporary directory and return its path.
    """

    def _write(content: str) -> Path:
        path = tmp_path / "install.yml"
        path.write_text(content)
        return path

    return _write


# ----------------------
# Tests
# ----------------------


def test_load_valid_files(live_system):
    """
    Test that valid YAML files load into the model they are validated against.
    """
    install = load_spec_file(VALID_INSTALL_FILE, InstallSpec)
    system = load_spec_file(VALID_SYSTEM_FILE, SystemSpec)

    assert isinstance(install, InstallSpec)
    assert install.disks.partitions.home == "100%FREE"
    assert isinstance(system, SystemSpec)
    assert system.system.user.name == "tester"


@pytest.mark.parametrize(
    "path, model",
    [(VALID_SYSTEM_FILE, InstallSpec), (VALID_INSTALL_FILE, SystemSpec)],
)
def test_load_rejects_file_of_the_other_model(path, model):
    """
    Test that a file validated against the wrong model fails, instead of its keys being ignored.
    """
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        load_spec_file(path, model, schema_only=True)


def test_load_runs_full_validation_by_default(live_system):
    """
    Test that the live-system checks run unless schema-only is requested.
    """
    live_system.disk_exists.return_value = False

    with pytest.raises(ValidationError, match="was not found on this machine"):
        load_spec_file(VALID_INSTALL_FILE, InstallSpec)


def test_load_schema_only(live_system):
    """
    Test that `schema_only=True` skips the live-system checks.
    """
    live_system.disk_exists.return_value = False

    load_spec_file(VALID_INSTALL_FILE, InstallSpec, schema_only=True)
    live_system.disk_exists.assert_not_called()


def test_load_missing_file(tmp_path):
    """
    Test that a missing file raises `ConfigFileNotFound`, naming it.
    """
    path = tmp_path / "missing.yml"

    with pytest.raises(ConfigFileNotFound, match=f"The file '{path}' does not exist"):
        load_spec_file(path, InstallSpec)


def test_load_directory(tmp_path):
    """
    Test that a path that can't be read as a file raises `UnreadableConfigFile`.
    """
    with pytest.raises(UnreadableConfigFile, match=f"Could not read '{tmp_path}': "):
        load_spec_file(tmp_path, InstallSpec)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_load_unreadable_file(write_config):
    """
    Test that a file without read permission raises `UnreadableConfigFile`.
    """
    path = write_config("disks: {}\n")
    path.chmod(0o000)

    with pytest.raises(UnreadableConfigFile, match="Permission denied"):
        load_spec_file(path, InstallSpec)


@pytest.mark.parametrize("content", ["disks: [unclosed\n", "key: value\n  bad: indent\n", "\tdisks: {}\n"])
def test_load_invalid_yaml(write_config, content):
    """
    Test that a file that isn't valid YAML raises `InvalidYAMLConfigFile`.
    """
    path = write_config(content)

    with pytest.raises(InvalidYAMLConfigFile, match="is not valid YAML"):
        load_spec_file(path, InstallSpec)


@pytest.mark.parametrize("content", ["", "\n", "# only a comment\n", "---\n"])
def test_load_empty_file(write_config, content):
    """
    Test that an empty file, or one with only comments, raises `InvalidYAMLConfigFile`.
    """
    path = write_config(content)

    with pytest.raises(InvalidYAMLConfigFile, match="is empty"):
        load_spec_file(path, InstallSpec)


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
        load_spec_file(path, InstallSpec)


def test_load_invalid_config(live_system, write_config):
    """
    Test that a mapping that doesn't match the contract raises a ValidationError.
    """
    path = write_config("disks: {}\n")

    with pytest.raises(ValidationError):
        load_spec_file(path, InstallSpec, schema_only=True)


def test_load_never_executes_yaml_tags(write_config):
    """
    Test that YAML tags that would build Python objects are rejected (safe_load), not executed.
    """
    path = write_config("disks: !!python/object/apply:os.system ['true']\n")

    with pytest.raises(InvalidYAMLConfigFile):
        load_spec_file(path, InstallSpec)
