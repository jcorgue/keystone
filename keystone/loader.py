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
    ConfigOutsideHosts,
    ConflictingValues,
    DuplicateKey,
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

# ----------------------
# Constants
# ----------------------

# Repo layout (ADR-0002): <repo>/keystone.yml, <repo>/hosts/<host>/config.yml and, optionally, the same in hosts/common
MANIFEST_FILE = "keystone.yml"
HOSTS_DIR = "hosts"
COMMON_DIR = "common"
CONFIG_FILE = "config.yml"


# ----------------------
# Internal exceptions
# ----------------------


class _MergeConflict(Exception):
    """Raised by `_merge`, which doesn't know the files, for its caller to name them. Carries the path of the key."""

    def __init__(self, key_path: tuple[str, ...]) -> None:
        self.key_path = key_path
        super().__init__(".".join(key_path))


class _RepeatedKey(Exception):
    """Raised by `_Loader`, which doesn't know the file, for its caller to name it. Carries the key and its lines."""

    def __init__(self, key: str, lines: tuple[int, int]) -> None:
        self.key = key
        self.lines = lines
        super().__init__(key)


# ----------------------
# Reading files
# ----------------------


class _Loader(yaml.SafeLoader):
    """
    PyYAML's safe loader, that also rejects a key repeated in a mapping: PyYAML would keep the last one in silence, and
    a section pasted twice would lose the first.
    """

    # `anchor` is a name or None, but PyYAML's type stubs declare it as a dict
    def compose_mapping_node(self, anchor: Any) -> yaml.MappingNode:
        """
        Compose a mapping as written, before PyYAML merges in what it takes from others (`<<`), which it may override.
        """
        node = super().compose_mapping_node(anchor)
        lines: dict[tuple[str, str], int] = {}
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            line = key.start_mark.line + 1
            name = (key.tag, key.value)
            if name in lines:
                raise _RepeatedKey(key.value, (lines[name], line))
            lines[name] = line
        return node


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
        DuplicateKey: If a section of the file has the same key twice.
        EmptyConfigFile: If the file holds nothing.
        ConfigFileNotMapping: If the file parses to something other than a mapping.
    """
    try:
        raw = config_file.read_text()
        data = yaml.load(raw, Loader=_Loader)

    except FileNotFoundError as e:
        raise ConfigFileNotFound(config_file) from e

    except OSError as e:
        raise UnreadableConfigFile(config_file, e.strerror or str(e)) from e

    except yaml.YAMLError as e:
        raise MalformedYAMLConfigFile(config_file, str(e)) from e

    except _RepeatedKey as e:
        raise DuplicateKey(config_file, e.key, e.lines) from e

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


# ----------------------
# Combining files
# ----------------------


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


def _lookup(key_path: tuple[str | int, ...], data: dict[str, Any]) -> Any:
    """
    Return the value of a key, given the keys that lead to it, itself included. An index into a list is not followed.

    Raises:
        KeyError: If the key isn't there. One set to `null` is.
    """
    current: Any = data
    for key in key_path:
        if not isinstance(current, dict) or key not in current:
            raise KeyError(key)
        current = cast(Any, current[key])  # yaml is untyped, so a value can be anything
    return current


def _files_with(key_path: tuple[str | int, ...], files: dict[Path, dict[str, Any]]) -> list[Path]:
    """
    Find which config files set a key, whatever its value: `null` counts.

    Args:
        key_path (tuple[str | int, ...]): Keys that lead to it from the root of the config, itself included.
        files (dict[Path, dict[str, Any]]): The contents of each file, as `_read_imports` returns them.

    Returns:
        list[Path]: The files that set it, in the order of `files`. Empty if none does.
    """
    matches: list[Path] = []
    for file, data in files.items():
        try:
            _lookup(key_path, data)
        except KeyError:
            continue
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


# ----------------------
# Reading a host
# ----------------------


def _list_hosts(repo: Path) -> list[str]:
    """
    Return the hosts of a config repo: the directories under `hosts/`, sorted, except `common`, which holds what they
    share. Empty if `hosts/` doesn't exist.
    """
    hosts_dir = repo / HOSTS_DIR
    if not hosts_dir.is_dir():
        return []
    return sorted(path.name for path in hosts_dir.iterdir() if path.is_dir() and path.name != COMMON_DIR)


def _read_host_dir(hosts_dir: Path, name: str) -> dict[Path, dict[str, Any]]:
    """
    Read the `config.yml` of a directory of `hosts/`, with its imports.

    Args:
        hosts_dir (Path): Resolved path of the repo's `hosts/`.
        name (str): Name of a directory in it: a host, or `common`.

    Returns:
        dict[Path, dict[str, Any]]: The contents of each file, as `_read_imports` returns them.

    Raises:
        RepoFileMissing: If the directory has no `config.yml`.
        ConfigOutsideHosts: If its `config.yml` resolves outside `hosts_dir`.
        EmptyConfigFile and the errors of the imports: See `_read_imports`.
    """
    entry = hosts_dir / name / CONFIG_FILE
    if not entry.is_file():
        raise RepoFileMissing(hosts_dir.parent, f"{HOSTS_DIR}/{name}/{CONFIG_FILE}")

    # `_read_imports` only checks the imports, not the file it starts from
    target = entry.resolve()
    if not target.is_relative_to(hosts_dir):
        raise ConfigOutsideHosts(entry, target)

    return _read_imports(entry, hosts_dir)


def _read_common(hosts_dir: Path) -> dict[Path, dict[str, Any]]:
    """
    Read the files of `hosts/common`, as `_read_host_dir` does. Empty if it doesn't exist or its `config.yml` is empty:
    `common` is optional and needn't be a complete config.
    """
    if not (hosts_dir / COMMON_DIR).is_dir():
        return {}
    try:
        return _read_host_dir(hosts_dir, COMMON_DIR)
    except EmptyConfigFile:  # always its config.yml: an imported file may be empty
        return {}


def _read_host_files(hosts_dir: Path, host: str) -> tuple[dict[str, Any], dict[Path, dict[str, Any]]]:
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
        RepoFileMissing: If the host has no `config.yml`, or `common` exists without one.
        ConfigOutsideHosts: If either `config.yml` is a symlink to something outside `hosts_dir`.
        EmptyConfigFile: If the host's `config.yml` is empty.
        ConfigFileNotFound, InvalidImports, ImportOutsideHosts, ImportCycle, UnreadableConfigFile,
            InvalidYAMLConfigFile: See `_read_imports`.
    """
    host_files = _read_host_dir(hosts_dir, host)
    common_files = _read_common(hosts_dir)

    host_config = _combine_files(host_files)
    common_config = _combine_files(common_files)

    config = _merge(common_config, host_config, override=True)
    return config, host_files | common_files


# ----------------------
# Validating
# ----------------------


def _split_config(config: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Split a config between its two root models.

    Args:
        config (dict[str, Any]): The combined config of a host. It isn't modified.

    Returns:
        tuple[dict[str, Any], dict[str, Any]]: The data for `InstallSpec`, which only gets its own fields, and the data
            for `SystemSpec`, which gets the rest. A misspelled key ends up in the second, that rejects it.
    """
    install_config: dict[str, Any] = {}
    system_config: dict[str, Any] = deepcopy(config)

    for install_field in InstallSpec.model_fields:
        if install_field in system_config:
            install_config[install_field] = system_config.pop(install_field)

    return (install_config, system_config)


def _validate_model[M: BaseModel](
    data: dict[str, Any], model: type[M], schema_only: bool = False, warn_unchecked: bool = False
) -> M:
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


def _locate_element(
    location: tuple[str | int, ...], config: dict[str, Any], files: dict[Path, dict[str, Any]]
) -> tuple[Path, tuple[str | int, ...]] | None:
    """
    Do the work of `_locate_error` for an error in an element of a list, or return None if it isn't in one.

    The list may add up the ones of several files, so its index says nothing to the user. The element itself does: it is
    the same in the file it comes from.
    """
    depth = next((i for i, part in enumerate(location) if isinstance(part, int)), None)
    if depth is None:
        return None

    list_path, index = location[:depth], cast(int, location[depth])
    try:
        element = _lookup(list_path, config)[index]
    except (KeyError, IndexError, TypeError):  # the number isn't an index, e.g. it's a key written as `5:`
        return None

    for file in _files_with(list_path, files):
        elements = _lookup(list_path, files[file])
        if isinstance(elements, list) and element in elements:
            return file, (*list_path, cast(list[Any], elements).index(element), *location[depth + 1 :])
    return None


def _locate_error(
    location: tuple[str | int, ...], config: dict[str, Any], files: dict[Path, dict[str, Any]]
) -> tuple[Path, tuple[str | int, ...]]:
    """
    Find the config file to blame for a validation error, and where the error is in it.

    It is the file that sets the key. If none does, because it's a required one that is missing, it is the one with the
    section it belongs to or, without a section either, the host's `config.yml`.

    Args:
        location (tuple[str | int, ...]): Location of the error in `config`, as Pydantic reports it.
        config (dict[str, Any]): The combined config, as `_read_host_files` returns it.
        files (dict[Path, dict[str, Any]]): The contents of each file, as `_read_host_files` returns them. At least one.

    Returns:
        tuple[Path, tuple[str | int, ...]]: The file and the location in it, which only differs from the one in `config`
            in the index of a list element. If several files match, the first one: the host's go before those of
            `common`, which they override.
    """
    located = _locate_element(location, config, files)
    if located is not None:
        return located

    key_path = location
    matches = _files_with(key_path, files)
    # Up one level at a time. It always ends: every file matches the empty path, the root of the config
    while not matches:
        key_path = key_path[:-1]
        matches = _files_with(key_path, files)
    return matches[0], location


# ----------------------
# Loading
# ----------------------


def load_spec_file[M: BaseModel](config_file: Path, model: type[M]) -> M:
    """
    Read a YAML config file that stands on its own, without imports, and validate it against its root model.

    Args:
        config_file (Path): Path of the config file.
        model (type[M]): Root model of the file, e.g. `RepoManifest` for `keystone.yml`.

    Returns:
        M: The validated file contents.

    Raises:
        ConfigFileNotFound, UnreadableConfigFile, InvalidYAMLConfigFile: See `_read_file`.
        ValidationError: If the contents don't validate against `model`.
    """
    return _validate_model(_read_file(config_file), model)


def load_host_config(
    repo: Path, host: str, schema_only: bool = False, warn_unchecked: bool = False
) -> tuple[InstallSpec, SystemSpec]:
    """
    Load and validate the config of one host from a local config repo (ADR-0002).

    The manifest is checked first: a repo written for another keystone version or config schema can't be validated
    meaningfully. The host must be one of the directories under `hosts/`, which also keeps `host` from pointing
    outside the repo (e.g. `../..`).

    Both specs are validated even if the first one fails, so a single run reports every problem, each under the file it
    comes from. A file that can't be read, parsed or combined still stops at once: there is nothing to validate.

    Args:
        repo (Path): Root of the config repo.
        host (str): Name of a directory under `hosts/`.
        schema_only (bool): Skip semantic validation.
        warn_unchecked (bool): Warn about and skip the checks this machine can't run (e.g. listing volume groups without
            root), instead of failing.

    Returns:
        tuple[InstallSpec, SystemSpec]: The validated config of the host, on top of the one in `common`: what only
            `install` can apply, and the rest.

    Raises:
        RepoNotADirectory: If `repo` is not a directory.
        RepoWithoutManifest: If `repo` has no `keystone.yml` at its root.
        IncompatibleKeystoneVersion, UnsupportedSchemaVersion: If this keystone can't use the repo.
        HostNotFound: If `host` is not a directory under `hosts/`.
        RepoFileMissing, ConfigOutsideHosts, ConflictingValues, ConfigFileNotFound, InvalidImports, ImportOutsideHosts,
            ImportCycle, UnreadableConfigFile, InvalidYAMLConfigFile: See `_read_host_files`.
        InvalidConfig: If the manifest, or the host's config, doesn't validate. Carries the errors of each file.
    """
    if not repo.is_dir():
        raise RepoNotADirectory(repo)

    manifest_file = repo / MANIFEST_FILE
    if not manifest_file.is_file():
        raise RepoWithoutManifest(repo)

    # A bad manifest stops at once: without a known schema, nothing else can be validated
    try:
        manifest = load_spec_file(manifest_file, RepoManifest)
    except ValidationError as e:
        raise InvalidConfig({MANIFEST_FILE: e.errors()}) from e
    check_manifest(manifest)

    # Only directories under hosts/ are accepted, which also keeps `host` from escaping the repo (e.g. `../..`)
    hosts = _list_hosts(repo)
    if host not in hosts:
        raise HostNotFound(host, repo / HOSTS_DIR, hosts)

    hosts_dir = (repo / HOSTS_DIR).resolve()
    config, files = _read_host_files(hosts_dir, host)
    install_config, system_config = _split_config(config)

    errors: dict[str, list[ErrorDetails]] = {}

    def _validate[M: BaseModel](data: dict[str, Any], model: type[M]) -> M | None:
        """Validate one part of the config, recording each error under its file instead of raising them."""
        try:
            return _validate_model(data, model, schema_only, warn_unchecked)
        except ValidationError as e:
            for error in e.errors():
                file, error["loc"] = _locate_error(error["loc"], config, files)
                errors.setdefault(f"{HOSTS_DIR}/{file.relative_to(hosts_dir)}", []).append(error)
            return None

    install_spec = _validate(install_config, InstallSpec)
    system_spec = _validate(system_config, SystemSpec)
    if install_spec is None or system_spec is None:
        raise InvalidConfig(errors)
    return install_spec, system_spec
