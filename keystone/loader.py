"""
Load the config of a host from a config repo: read its files and validate them against the models in `contract.py`.
"""

from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import BaseModel, ValidationError

from keystone.contract import InstallSpec, RepoManifest, SystemSpec, check_manifest
from keystone.exceptions import (
    ConfigFileNotFound,
    ConfigFileNotMapping,
    EmptyConfigFile,
    HostNotFound,
    InvalidConfig,
    MalformedYAMLConfigFile,
    RepoFileMissing,
    RepoNotADirectory,
    RepoWithoutManifest,
    UnreadableConfigFile,
)

# Repo layout (ADR-0002): <repo>/keystone.yml and <repo>/hosts/<host>/{install,system}.yml
MANIFEST_FILE = "keystone.yml"
HOSTS_DIR = "hosts"
INSTALL_FILE = "install.yml"
SYSTEM_FILE = "system.yml"


def _read_file(config_file: Path) -> dict[str, Any]:
    """
    Read a YAML config file, without validating what it holds.

    Args:
        config_file (Path): Path of the config file.

    Returns:
        dict[str, Any]: The file contents.

    Raises:
        ConfigFileNotFound: If the file does not exist.
        UnreadableConfigFile: If the file exists but cannot be read, e.g. a permissions problem or an I/O error.
        MalformedYAMLConfigFile: If the file is not parseable as YAML.
        EmptyConfigFile: If the file holds nothing.
        ConfigFileNotMapping: If the file parses to something other than a mapping.
    """
    try:
        raw = config_file.read_text()
        data = yaml.safe_load(raw)

    except FileNotFoundError as e:
        raise ConfigFileNotFound(config_file) from e

    except OSError as e:
        raise UnreadableConfigFile(config_file, e.strerror or str(e)) from e

    except yaml.YAMLError as e:
        raise MalformedYAMLConfigFile(config_file, str(e)) from e

    if data is None:
        raise EmptyConfigFile(config_file)

    if not isinstance(data, dict):
        raise ConfigFileNotMapping(config_file, type(data).__name__)

    return cast(dict[str, Any], data)  # yaml is untyped. A key that isn't a string fails later, in the validation


def _validate_model[M: BaseModel](data: dict[str, Any], model: type[M], schema_only: bool, warn_unchecked: bool) -> M:
    """
    Validate config data against its root model.

    Args:
        data (dict[str, Any]): The config, as read from its files.
        model (type[M]): Root model of the data, e.g. `InstallSpec`.
        schema_only (bool): Skip semantic validation.
        warn_unchecked (bool): Warn about and skip the checks this machine can't run (e.g. listing volume groups without
            root), instead of failing.

    Returns:
        M: The validated config.

    Raises:
        ValidationError: If the data doesn't validate against `model`.
    """
    return model.model_validate(data, context={"schema_only": schema_only, "warn_unchecked": warn_unchecked})


def load_spec_file[M: BaseModel](
    config_file: Path, model: type[M], schema_only: bool = False, warn_unchecked: bool = False
) -> M:
    """
    Read a YAML config file and validate it against its root model.

    Args:
        config_file (Path): Path of the config file.
        model (type[M]): Root model of the file, e.g. `InstallSpec` for `install.yml`.
        schema_only (bool): Skip semantic validation.
        warn_unchecked (bool): Warn about and skip the checks this machine can't run (e.g. listing volume groups without
            root), instead of failing.

    Returns:
        M: The validated file contents.

    Raises:
        ConfigFileNotFound, UnreadableConfigFile, InvalidYAMLConfigFile: See `_read_file`.
        ValidationError: If the contents don't validate against `model`.
    """
    return _validate_model(_read_file(config_file), model, schema_only, warn_unchecked)


def _list_hosts(repo: Path) -> list[str]:
    """
    Return the hosts of a config repo: the directories under `hosts/`, sorted. Empty if `hosts/` doesn't exist.
    """
    hosts_dir = repo / HOSTS_DIR
    if not hosts_dir.is_dir():
        return []
    return sorted(path.name for path in hosts_dir.iterdir() if path.is_dir())


def load_host_config(
    repo: Path, host: str, schema_only: bool = False, warn_unchecked: bool = False
) -> tuple[InstallSpec, SystemSpec]:
    """
    Load and validate the config of one host from a local config repo (ADR-0002).

    The manifest is checked first: a repo written for another keystone version or config schema can't be validated
    meaningfully. The host must be one of the directories under `hosts/`, which also keeps `host` from pointing
    outside the repo (e.g. `../..`).

    Both host files are validated even if the first one fails, so a single run reports every problem. A file that
    can't be read or parsed still stops at once: there is nothing to validate in it.

    Args:
        repo (Path): Root of the config repo.
        host (str): Name of a directory under `hosts/`.
        schema_only (bool): Skip semantic validation.
        warn_unchecked (bool): Warn about and skip the checks this machine can't run (e.g. listing volume groups without
            root), instead of failing.

    Returns:
        tuple[InstallSpec, SystemSpec]: The validated `install.yml` and `system.yml` of the host.

    Raises:
        RepoNotADirectory: If `repo` is not a directory.
        RepoWithoutManifest: If `repo` has no `keystone.yml` at its root.
        IncompatibleKeystoneVersion, UnsupportedSchemaVersion: If this keystone can't use the repo.
        HostNotFound: If `host` is not a directory under `hosts/`.
        RepoFileMissing: If the host lacks one of its files: the repo doesn't have the expected layout.
        UnreadableConfigFile, InvalidYAMLConfigFile: See `load_spec_file`.
        InvalidConfig: If the manifest, or either host file, doesn't validate. Carries the errors of each file.
    """
    if not repo.is_dir():
        raise RepoNotADirectory(repo)

    manifest_file = repo / MANIFEST_FILE
    if not manifest_file.is_file():
        raise RepoWithoutManifest(repo)

    errors: dict[str, ValidationError] = {}

    def _load[M: BaseModel](file: str, model: type[M]) -> M | None:
        """Validate one file of the repo, recording its errors instead of raising them."""
        try:
            return load_spec_file(repo / file, model, schema_only, warn_unchecked)
        except ConfigFileNotFound as e:
            # Within a repo a missing file is a layout problem, not a wrong path given by the user
            raise RepoFileMissing(repo, file) from e
        except ValidationError as e:
            errors[file] = e
            return None

    # Unlike the host files below, a bad manifest stops at once: without a known schema, nothing else can be validated
    manifest = _load(MANIFEST_FILE, RepoManifest)
    if manifest is None:
        raise InvalidConfig(errors)
    check_manifest(manifest)

    # Only directories under hosts/ are accepted, which also keeps `host` from escaping the repo (e.g. `../..`)
    hosts = _list_hosts(repo)
    if host not in hosts:
        raise HostNotFound(host, repo / HOSTS_DIR, hosts)

    host_dir = f"{HOSTS_DIR}/{host}"
    install = _load(f"{host_dir}/{INSTALL_FILE}", InstallSpec)
    system = _load(f"{host_dir}/{SYSTEM_FILE}", SystemSpec)
    if install is None or system is None:
        raise InvalidConfig(errors)
    return install, system
