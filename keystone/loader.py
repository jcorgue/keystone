"""
Load the config of a host from a config repo: read its files and validate them against the models in `contract.py`.
"""

from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import BaseModel, ValidationError
from pydantic_core import ErrorDetails

from keystone.contract import InstallSpec, RepoManifest, SystemSpec, check_manifest
from keystone.exceptions import (
    ConfigFileNotFound,
    ConfigFileNotMapping,
    ConflictingValues,
    EmptyConfigFile,
    HostNotFound,
    ImportCycle,
    ImportOutsideHosts,
    InvalidConfig,
    InvalidImports,
    MalformedYAMLConfigFile,
    RepoFileMissing,
    RepoNotADirectory,
    RepoWithoutManifest,
    UnreadableConfigFile,
)

# Repo layout (ADR-0002): <repo>/keystone.yml and <repo>/hosts/<host>/{install,system}.yml
MANIFEST_FILE = "keystone.yml"
HOSTS_DIR = "hosts"
COMMON_DIR = "common"
CONFIG_FILE = "config.yml"
INSTALL_FILE = "install.yml"
SYSTEM_FILE = "system.yml"


class _MergeConflict(Exception):
    """Raised by `_merge`, which doesn't know the files, for its caller to name them. Carries the path of the key."""

    def __init__(self, key_path: tuple[str, ...]) -> None:
        self.key_path = key_path
        super().__init__(".".join(key_path))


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


def _read_imports(config_file: Path, hosts_dir: Path, chain: tuple[Path, ...] = ()) -> dict[Path, dict[str, Any]]:
    """
    Read a config file and every file it imports, directly or through another one (ADR-0002).

    The files aren't combined nor validated. Import paths are relative to the file that declares them.

    Args:
        config_file (Path): Path of the config file.
        hosts_dir (Path): Resolved path of the repo's `hosts/`, which every import has to be in.
        chain (tuple[Path, ...]): Files that led to this one, each imported by the previous. Empty for the first.

    Returns:
        dict[Path, dict[str, Any]]: The contents of each file by its resolved path, without the `imports` key. A file
            imported more than once is there only once.

    Raises:
        InvalidImports: If `imports` isn't a list, or one of its elements isn't a path.
        ImportOutsideHosts: If an import resolves outside `hosts_dir`, e.g. through a symlink.
        ImportCycle: If a file imports itself, directly or through others.
        EmptyConfigFile: If the first file is empty. An imported one may be.
        ConfigFileNotFound, UnreadableConfigFile, InvalidYAMLConfigFile: See `_read_file`.
    """
    config_file = config_file.resolve()  # one path per file: `sub/../a.yml` is `a.yml`
    if config_file in chain:
        raise ImportCycle((*chain[chain.index(config_file) :], config_file))

    try:
        data = _read_file(config_file)
    except EmptyConfigFile:
        if not chain:
            raise
        # An imported file may have everything commented out
        data = {}

    imports = data.pop("imports", [])
    files: dict[Path, dict[str, Any]] = {config_file: data}

    if not isinstance(imports, list):
        raise InvalidImports(config_file, type(imports).__name__)

    for import_path in cast(list[Any], imports):  # yaml is untyped, so an element can be anything
        if not isinstance(import_path, str):
            raise InvalidImports(config_file, type(import_path).__name__)

        imported_file = (config_file.parent / import_path).resolve()
        # What keystone applies has to be in the commit, so nothing outside hosts/ can be imported
        if not imported_file.is_relative_to(hosts_dir):
            raise ImportOutsideHosts(config_file, import_path)
        files.update(_read_imports(imported_file, hosts_dir, (*chain, config_file)))

    return files


def _merge(
    base: dict[str, Any], other: dict[str, Any], key_path: tuple[str, ...] = (), override: bool = False
) -> dict[str, Any]:
    """
    Combine two config dicts into a new one, key by key (ADR-0002).

    Dicts are combined recursively, and lists are added up, without the elements of `other` that are already there.

    Args:
        base (dict[str, Any]): Dict to start from. It isn't modified.
        other (dict[str, Any]): Dict to add to it. It isn't modified.
        key_path (tuple[str, ...]): Keys that led to these dicts from the root of the config. Empty for the root.
        override (bool): Whether `other` wins when both have the same key and its values can't be combined, as a host
            does over `common`. Otherwise it's an error.

    Returns:
        dict[str, Any]: The combined config.

    Raises:
        _MergeConflict: Without `override`, if both have the same key and its values are neither two dicts nor two
            lists, even if they are equal.
    """
    merged: dict[str, Any] = deepcopy(base)

    for key, value in other.items():
        if key not in base:
            merged[key] = value
            continue
        if isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _merge(merged[key], other[key], (*key_path, key), override)

        elif isinstance(merged[key], list) and isinstance(value, list):
            for item in other[key]:
                if item not in merged[key]:
                    merged[key].append(item)

        # other wins if `override` when values cannot be added up
        elif override:
            merged[key] = value

        else:
            raise _MergeConflict((*key_path, key))

    return merged


def _files_with(key_path: tuple[str, ...], files: dict[Path, dict[str, Any]]) -> list[Path]:
    """
    Find which config files set a key, whatever its value: `null` counts.

    Args:
        key_path (tuple[str, ...]): Keys that lead to it from the root of the config, itself included.
        files (dict[Path, dict[str, Any]]): The contents of each file, as `_read_imports` returns them.

    Returns:
        list[Path]: The files that set it, in the order of `files`. Empty if none does.
    """
    matches: list[Path] = []
    for file, data in files.items():
        current: Any = data
        for key in key_path:
            if not isinstance(current, dict):
                break
            if key not in current:
                break
            current = cast(Any, current[key])  # yaml is untyped, so a value can be anything
        else:
            matches.append(file)
    return matches


def _combine_files(files: dict[Path, dict[str, Any]]) -> dict[str, Any]:
    """
    Combine the config files of a host, or of `common`, into a single config (ADR-0002).

    Args:
        files (dict[Path, dict[str, Any]]): The contents of each file, as `_read_imports` returns them.

    Returns:
        dict[str, Any]: The combined config.

    Raises:
        ConflictingValues: If several files set the same key, unless all its values are dicts or all are lists.
    """
    config: dict[str, Any] = {}

    for data in files.values():
        try:
            config = _merge(config, data)

        except _MergeConflict as e:
            raise ConflictingValues(e.key_path, _files_with(e.key_path, files)) from e

    return config


def read_host_files(hosts_dir: Path, host: str) -> tuple[dict[str, Any], dict[Path, dict[str, Any]]]:
    """
    Read the config of a host: its `config.yml` on top of the one in `common`, if there is one, each with its imports
    (ADR-0002).

    The result isn't validated.

    Args:
        hosts_dir (Path): Resolved path of the repo's `hosts/`.
        host (str): Name of a directory in it.

    Returns:
        tuple[dict[str, Any], dict[Path, dict[str, Any]]]: The combined config, and the contents of each file it comes
            from. The host's files go first: when `common` sets the same key, the first file that has it is the one
            whose value counts.

    Raises:
        ConflictingValues: If two files of the host, or two of `common`, set the same key to values that don't add up.
        ConfigFileNotFound: If the host has no `config.yml`, or a file imports one that doesn't exist.
        EmptyConfigFile, InvalidImports, ImportOutsideHosts, ImportCycle, UnreadableConfigFile, InvalidYAMLConfigFile:
            See `_read_imports`.
    """
    host_entry = hosts_dir / host / CONFIG_FILE
    common_entry = hosts_dir / COMMON_DIR / CONFIG_FILE

    host_files = _read_imports(host_entry, hosts_dir)
    common_files = _read_imports(common_entry, hosts_dir) if common_entry.is_file() else {}

    host_config = _combine_files(host_files)
    common_config = _combine_files(common_files)

    config = _merge(common_config, host_config, override=True)
    return config, host_files | common_files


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

    errors: dict[str, list[ErrorDetails]] = {}

    def _load[M: BaseModel](file: str, model: type[M]) -> M | None:
        """Validate one file of the repo, recording its errors instead of raising them."""
        try:
            return load_spec_file(repo / file, model, schema_only, warn_unchecked)
        except ConfigFileNotFound as e:
            # Within a repo a missing file is a layout problem, not a wrong path given by the user
            raise RepoFileMissing(repo, file) from e
        except ValidationError as e:
            errors[file] = e.errors()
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
