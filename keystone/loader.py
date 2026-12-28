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
        config_data = _read_file(config_file)
    except EmptyConfigFile:
        if not chain:
            raise
        # An imported file may have everything commented out
        config_data = {}

    imports = config_data.pop("imports", [])
    out: dict[Path, dict[str, Any]] = {config_file: config_data}

    if not isinstance(imports, list):
        raise InvalidImports(config_file, type(imports).__name__)

    for imp in cast(list[Any], imports):  # yaml is untyped, so an element can be anything
        if not isinstance(imp, str):
            raise InvalidImports(config_file, type(imp).__name__)

        imported_file = (config_file.parent / imp).resolve()
        # What keystone applies has to be in the commit, so nothing outside hosts/ can be imported
        if not imported_file.is_relative_to(hosts_dir):
            raise ImportOutsideHosts(config_file, imp)
        out.update(_read_imports(imported_file, hosts_dir, (*chain, config_file)))

    return out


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
