"""
Suite of tests for loading config: single files (`load_spec_file`), files with their imports (`_read_imports`), how
their contents are combined (`_merge`, `_files_with`, `_combine_files`, `read_host_files`) and hosts of a config repo
(`load_host_config`).
"""

import os
import shutil
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from keystone.contract import InstallSpec, SystemSpec
from keystone.exceptions import (
    CheckSkipped,
    ConfigFileNotFound,
    ConfigFileNotMapping,
    ConflictingValues,
    EmptyConfigFile,
    HostNotFound,
    ImportCycle,
    ImportOutsideHosts,
    IncompatibleKeystoneVersion,
    InvalidConfig,
    InvalidImports,
    InvalidYAMLConfigFile,
    MalformedYAMLConfigFile,
    ProbeFailed,
    RepoFileMissing,
    RepoNotADirectory,
    RepoWithoutManifest,
    UnreadableConfigFile,
)
from keystone.loader import (
    _combine_files,
    _files_with,
    _merge,
    _MergeConflict,
    _read_imports,
    load_host_config,
    load_spec_file,
    read_host_files,
)
from tests.fixtures import VALID_HOST, VALID_INSTALL_FILE, VALID_REPO, VALID_SYSTEM_FILE, validation_errors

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


@pytest.fixture
def repo(tmp_path) -> Path:
    """
    Copy of the valid test repo that tests can modify.
    """
    return Path(shutil.copytree(VALID_REPO, tmp_path / "repo"))


def _touch(path: Path) -> Path:
    """
    Create an empty file and return its path.
    """
    path.touch()
    return path


# ----------------------
# Tests - load_spec_file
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
    with pytest.raises(ValidationError) as exc_info:
        load_spec_file(path, model, schema_only=True)

    assert "extra_forbidden" in {error_type for _, error_type, _ in validation_errors(exc_info.value)}


@pytest.mark.parametrize("load", [load_spec_file, load_host_config])
def test_load_passes_warn_unchecked(live_system, repo, load):
    """
    Test that `warn_unchecked` reaches validation through both loaders: a probe that fails skips its check with a
    warning instead of stopping.
    """
    live_system.list_volume_groups.side_effect = ProbeFailed(["pvs"], 5, "Permission denied")
    args = (repo / "hosts" / VALID_HOST / "install.yml", InstallSpec) if load is load_spec_file else (repo, VALID_HOST)

    with pytest.warns(CheckSkipped):
        load(*args, warn_unchecked=True)


def test_load_runs_full_validation_by_default(live_system):
    """
    Test that the live-system checks run unless schema-only is requested.
    """
    live_system.disk_exists.return_value = False

    with pytest.raises(ValidationError) as exc_info:
        load_spec_file(VALID_INSTALL_FILE, InstallSpec)

    assert [error_type for _, error_type, _ in validation_errors(exc_info.value)] == ["disk_not_found"]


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

    with pytest.raises(ConfigFileNotFound) as exc_info:
        load_spec_file(path, InstallSpec)
    assert exc_info.value.path == path


def test_load_directory(tmp_path):
    """
    Test that a path that can't be read as a file raises `UnreadableConfigFile`.
    """
    with pytest.raises(UnreadableConfigFile) as exc_info:
        load_spec_file(tmp_path, InstallSpec)
    assert exc_info.value.path == tmp_path
    assert exc_info.value.reason == "Is a directory"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_load_unreadable_file(write_config):
    """
    Test that a file without read permission raises `UnreadableConfigFile`.
    """
    path = write_config("disks: {}\n")
    path.chmod(0o000)

    with pytest.raises(UnreadableConfigFile) as exc_info:
        load_spec_file(path, InstallSpec)
    assert exc_info.value.reason == "Permission denied"


@pytest.mark.parametrize(
    "content",
    [
        "disks: [unclosed\n",
        "key: value\n  bad: indent\n",
        "\tdisks: {}\n",
        # A tag that would build a Python object: rejected by safe_load, never executed
        "disks: !!python/object/apply:os.system ['true']\n",
    ],
)
def test_load_malformed_yaml(write_config, content):
    """
    Test that a file that isn't valid YAML raises `MalformedYAMLConfigFile`, with the parser's error.
    """
    path = write_config(content)

    with pytest.raises(MalformedYAMLConfigFile) as exc_info:
        load_spec_file(path, InstallSpec)
    assert exc_info.value.path == path
    assert exc_info.value.error


@pytest.mark.parametrize("content", ["", "\n", "# only a comment\n", "---\n"])
def test_load_empty_file(write_config, content):
    """
    Test that a file that is empty, or only has comments, raises `EmptyConfigFile`.
    """
    path = write_config(content)

    with pytest.raises(EmptyConfigFile) as exc_info:
        load_spec_file(path, InstallSpec)
    assert exc_info.value.path == path


@pytest.mark.parametrize(
    "content, found",
    [("- a\n- b\n", "list"), ("just a string\n", "str"), ("42\n", "int"), ("true\n", "bool")],
)
def test_load_not_a_mapping(write_config, content, found):
    """
    Test that a file that is valid YAML but not a mapping raises `ConfigFileNotMapping`, with what it holds instead.
    """
    path = write_config(content)

    with pytest.raises(ConfigFileNotMapping) as exc_info:
        load_spec_file(path, InstallSpec)
    assert (exc_info.value.path, exc_info.value.found) == (path, found)


def test_load_invalid_config(live_system, write_config):
    """
    Test that a mapping that doesn't match the contract raises a ValidationError.
    """
    path = write_config("disks: {}\n")

    with pytest.raises(ValidationError):
        load_spec_file(path, InstallSpec, schema_only=True)


# ----------------------
# Tests - Files with imports
# ----------------------


@pytest.fixture
def hosts_dir(tmp_path) -> Path:
    """
    Empty `hosts/` directory, resolved as `_read_imports` expects it.
    """
    path = tmp_path.resolve() / "hosts"
    path.mkdir()
    return path


def _write(path: Path, content: str) -> Path:
    """
    Write a config file, creating its directory, and return its path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def test_read_imports_without_imports(hosts_dir):
    """
    A file without imports is returned alone.
    """
    config = _write(hosts_dir / "vm/config.yml", "a: 1")

    assert _read_imports(config, hosts_dir) == {config: {"a": 1}}


def test_read_imports_nested(hosts_dir):
    """
    Imports are followed through other files, each path relative to the file that declares it, and the `imports` key is
    left out of the data.
    """
    config = _write(hosts_dir / "vm/config.yml", "imports: [parts/disks.yml]\na: 1")
    disks = _write(hosts_dir / "vm/parts/disks.yml", "imports: [extra.yml, ../../shared.yml]\nb: 2")
    extra = _write(hosts_dir / "vm/parts/extra.yml", "c: 3")
    shared = _write(hosts_dir / "shared.yml", "d: 4")

    assert _read_imports(config, hosts_dir) == {config: {"a": 1}, disks: {"b": 2}, extra: {"c": 3}, shared: {"d": 4}}


def test_read_imports_same_file_twice(hosts_dir):
    """
    A file imported by two others, with its path written in different ways, is returned once and isn't a cycle.
    """
    config = _write(hosts_dir / "config.yml", "imports: [b.yml, c.yml]\na: 1")
    b = _write(hosts_dir / "b.yml", "imports: [d.yml]\nb: 2")
    c = _write(hosts_dir / "c.yml", "imports: [../hosts/d.yml]\nc: 3")
    d = _write(hosts_dir / "d.yml", "d: 4")

    assert _read_imports(config, hosts_dir) == {config: {"a": 1}, b: {"b": 2}, c: {"c": 3}, d: {"d": 4}}


@pytest.mark.parametrize(
    ("imports", "found"),
    [("disks.yml", "str"), ("", "NoneType"), ("{a: b}", "dict"), ("[5]", "int"), ("[[disks.yml]]", "list")],
)
def test_read_imports_not_a_list_of_paths(hosts_dir, imports, found):
    """
    `imports` has to be a list of strings. The error names the file and the type found.
    """
    config = _write(hosts_dir / "config.yml", f"imports: {imports}")

    with pytest.raises(InvalidImports) as exc_info:
        _read_imports(config, hosts_dir)

    assert (exc_info.value.path, exc_info.value.found) == (config, found)


@pytest.mark.parametrize("content", ["", "# a: 1\n"], ids=["empty", "only-comments"])
def test_read_imports_empty_file(hosts_dir, content):
    """
    An imported file may be empty, e.g. with everything commented out, but the first one may not.
    """
    empty = _write(hosts_dir / "empty.yml", content)
    config = _write(hosts_dir / "config.yml", "imports: [empty.yml]\na: 1")

    assert _read_imports(config, hosts_dir) == {config: {"a": 1}, empty: {}}
    with pytest.raises(EmptyConfigFile) as exc_info:
        _read_imports(empty, hosts_dir)

    assert exc_info.value.path == empty


def test_read_imports_missing_file(hosts_dir):
    """
    An import that doesn't exist raises the same error as any other missing config file.
    """
    config = _write(hosts_dir / "config.yml", "imports: [missing.yml]")

    with pytest.raises(ConfigFileNotFound) as exc_info:
        _read_imports(config, hosts_dir)

    assert exc_info.value.path == hosts_dir / "missing.yml"


@pytest.mark.parametrize(
    ("files", "cycle"),
    [
        ({"config.yml": "config.yml"}, ["config.yml", "config.yml"]),
        ({"config.yml": "sub/b.yml", "sub/b.yml": "../config.yml"}, ["config.yml", "sub/b.yml", "config.yml"]),
        ({"config.yml": "b.yml", "b.yml": "c.yml", "c.yml": "b.yml"}, ["b.yml", "c.yml", "b.yml"]),
    ],
    ids=["itself", "through-a-subdirectory", "not-from-the-first-file"],
)
def test_read_imports_cycle(hosts_dir, files, cycle):
    """
    A cycle is an error that carries only the files in it, not the ones that led to it.
    """
    for name, imported in files.items():
        _write(hosts_dir / name, f"imports: [{imported}]")

    with pytest.raises(ImportCycle) as exc_info:
        _read_imports(hosts_dir / "config.yml", hosts_dir)

    assert exc_info.value.chain == tuple(hosts_dir / name for name in cycle)


@pytest.mark.parametrize(
    "make_import", [lambda _: "../../out.yml", str, lambda _: "link.yml"], ids=["up", "abs", "link"]
)
def test_read_imports_outside_hosts(hosts_dir, make_import):
    """
    An import that resolves outside `hosts/` is refused, even if the name of its directory starts the same. The error
    carries the path as the user wrote it.
    """
    outside = _write(hosts_dir.parent / "hosts-old/out.yml", "a: 1")
    _write(hosts_dir.parent / "out.yml", "a: 1")
    imported = make_import(outside)
    config = _write(hosts_dir / "vm/config.yml", f"imports: [{imported}]")
    (hosts_dir / "vm/link.yml").symlink_to(outside)

    with pytest.raises(ImportOutsideHosts) as exc_info:
        _read_imports(config, hosts_dir)

    assert (exc_info.value.path, exc_info.value.imported) == (config, imported)


# ----------------------
# Tests - Combining files
# ----------------------

_CONFLICTS = [
    pytest.param("es", "en", id="values"),
    pytest.param("es", "es", id="equal-values"),
    pytest.param(["es"], "en", id="list-and-value"),
    pytest.param({"a": 1}, ["en"], id="dict-and-list"),
    pytest.param({"a": 1}, None, id="dict-and-null"),
    pytest.param(None, {"a": 1}, id="null-and-dict"),
]
"""Pairs of values of the same key that don't add up."""


@pytest.mark.parametrize("override", [False, True])
def test_merge_adds_up(override):
    """
    Dicts are combined at any depth, and lists added up without repeating elements, whether or not `other` overrides.
    Neither dict is modified.
    """
    base = {"system": {"locale": "es", "ssh": {"ports": [22]}}, "users": [{"name": "ana"}]}
    other = {
        "system": {"timezone": "UTC", "ssh": {"ports": [2222, 22], "enabled": True}},
        "users": [{"name": "ana"}, {"name": "luis"}],
        "hostname": "laptop",
    }
    originals = deepcopy((base, other))

    assert _merge(base, other, override=override) == {
        "system": {"locale": "es", "timezone": "UTC", "ssh": {"ports": [22, 2222], "enabled": True}},
        "users": [{"name": "ana"}, {"name": "luis"}],
        "hostname": "laptop",
    }
    assert (base, other) == originals


@pytest.mark.parametrize(("first", "second"), _CONFLICTS)
def test_merge_conflict(first, second):
    """
    Any other pair of values of the same key is a conflict, that carries the whole path of the key.
    """
    with pytest.raises(_MergeConflict) as exc_info:
        _merge({"system": {"locale": first}}, {"system": {"locale": second}})

    assert exc_info.value.key_path == ("system", "locale")


@pytest.mark.parametrize(("first", "second"), _CONFLICTS)
def test_merge_override(first, second):
    """
    With `override`, the value of the second dict wins at any depth, `null` included.
    """
    merged = _merge({"system": {"locale": first, "a": 1}}, {"system": {"locale": second}}, override=True)

    assert merged == {"system": {"locale": second, "a": 1}}


@pytest.mark.parametrize(
    ("key_path", "expected"),
    [
        (("system", "locale"), ["a.yml", "b.yml"]),
        (("system", "timezone"), ["b.yml"]),
        (("system",), ["a.yml", "b.yml", "c.yml"]),
        (("network", "hostname"), []),
    ],
)
def test_files_with(key_path, expected):
    """
    A file sets a key if it's there, even as `null`. One where part of the path isn't a dict doesn't.
    """
    files = {
        Path("a.yml"): {"system": {"locale": "es"}},
        Path("b.yml"): {"system": {"locale": None, "timezone": "UTC"}},
        Path("c.yml"): {"system": "text"},
    }

    assert _files_with(key_path, files) == [Path(name) for name in expected]


def test_combine_files():
    """
    All the files end up in one config, empty ones included.
    """
    files = {
        Path("a.yml"): {"system": {"locale": "es"}, "packages": ["git"]},
        Path("b.yml"): {},
        Path("c.yml"): {"system": {"timezone": "UTC"}, "packages": ["git", "vim"]},
    }

    assert _combine_files(files) == {"system": {"locale": "es", "timezone": "UTC"}, "packages": ["git", "vim"]}


def test_combine_files_conflict():
    """
    A conflict names the key and only the files that set it.
    """
    files = {
        Path("a.yml"): {"system": {"locale": "es"}},
        Path("b.yml"): {"system": {"timezone": "UTC"}},
        Path("c.yml"): {"system": {"locale": "en"}},
    }

    with pytest.raises(ConflictingValues) as exc_info:
        _combine_files(files)

    assert exc_info.value.key_path == ("system", "locale")
    assert exc_info.value.files == [Path("a.yml"), Path("c.yml")]


def test_read_host_files_without_common(hosts_dir):
    """
    `common` is optional: without it, the config is the host's.
    """
    config = _write(hosts_dir / "vm/config.yml", "imports: [disks.yml]\na: 1")
    disks = _write(hosts_dir / "vm/disks.yml", "b: 2")

    assert read_host_files(hosts_dir, "vm") == ({"a": 1, "b": 2}, {config: {"a": 1}, disks: {"b": 2}})


def test_read_host_files_over_common(hosts_dir):
    """
    The host's values win over the ones in `common`, wherever each is set, and lists add up. The host's files go first.
    """
    host = _write(hosts_dir / "vm/config.yml", "imports: [system.yml]\npackages: [vim]")
    host_system = _write(hosts_dir / "vm/system.yml", "system: {locale: en}")
    common = _write(hosts_dir / "common/config.yml", "imports: [base.yml]\nsystem: {locale: es, timezone: UTC}")
    common_base = _write(hosts_dir / "common/base.yml", "packages: [git]")

    config, files = read_host_files(hosts_dir, "vm")

    assert config == {"system": {"locale": "en", "timezone": "UTC"}, "packages": ["git", "vim"]}
    assert list(files) == [host, host_system, common, common_base]


@pytest.mark.parametrize("name", ["vm", "common"])
def test_read_host_files_conflict(hosts_dir, name):
    """
    Two files of the host, or two of `common`, can't set the same value, and the error names only those two.
    """
    _write(hosts_dir / "vm/config.yml", "a: 1")
    _write(hosts_dir / "common/config.yml", "a: 1")
    config = _write(hosts_dir / name / "config.yml", "imports: [other.yml]\na: 1")
    other = _write(hosts_dir / name / "other.yml", "a: 2")

    with pytest.raises(ConflictingValues) as exc_info:
        read_host_files(hosts_dir, "vm")

    assert (exc_info.value.key_path, exc_info.value.files) == (("a",), [config, other])


# ----------------------
# Tests - load_host_config
# ----------------------


def test_load_host_config_valid(live_system):
    """
    Test that a host of a valid repo loads into its two specs, fully validated.
    """
    install, system = load_host_config(VALID_REPO, VALID_HOST)

    assert install.disks.disk == "/dev/vda"
    assert system.system.user.name == "tester"
    live_system.disk_exists.assert_called_once()


def test_load_host_config_schema_only(live_system):
    """
    Test that `schema_only=True` reaches both files.
    """
    live_system.disk_exists.return_value = False
    live_system.locale_exists.return_value = False

    load_host_config(VALID_REPO, VALID_HOST, schema_only=True)


@pytest.mark.parametrize("make_path", [lambda tmp: tmp / "missing", lambda tmp: _touch(tmp / "file")])
def test_load_host_config_repo_not_a_directory(tmp_path, make_path):
    """
    Test that a repo path that doesn't exist, or is a file, raises `InvalidRepo`.
    """
    path = make_path(tmp_path)

    with pytest.raises(RepoNotADirectory) as exc_info:
        load_host_config(path, VALID_HOST)
    assert exc_info.value.path == path


def test_load_host_config_without_manifest(repo):
    """
    Test that a directory without `keystone.yml` is not taken for a config repo.
    """
    (repo / "keystone.yml").unlink()

    with pytest.raises(RepoWithoutManifest) as exc_info:
        load_host_config(repo, VALID_HOST)
    assert exc_info.value.path == repo


def test_load_host_config_checks_manifest_first(repo):
    """
    Test that an incompatible manifest is reported before anything about the host.
    """
    (repo / "keystone.yml").write_text('schema_version: 1\nkeystone: ">=99"\n')

    with pytest.raises(IncompatibleKeystoneVersion):
        load_host_config(repo, "missing-host")


def test_load_host_config_unknown_host(repo):
    """
    Test that an unknown host raises `HostNotFound`, listing the hosts the repo has, sorted.
    """
    (repo / "hosts" / "alpha").mkdir()
    _touch(repo / "hosts" / "not-a-host.yml")

    with pytest.raises(HostNotFound) as exc_info:
        load_host_config(repo, "laptop")
    assert exc_info.value.host == "laptop"
    assert exc_info.value.hosts_dir == repo / "hosts"
    assert exc_info.value.available == ["alpha", "test"]


def test_load_host_config_without_hosts(repo):
    """
    Test that a repo without `hosts/` reports that it has no hosts.
    """
    shutil.rmtree(repo / "hosts")

    with pytest.raises(HostNotFound) as exc_info:
        load_host_config(repo, VALID_HOST)
    assert exc_info.value.available == []


@pytest.mark.parametrize("host", ["..", "../hosts/test", "test/../test", ".", ""])
def test_load_host_config_rejects_paths(repo, host):
    """
    Test that the host must be the name of a directory under `hosts/`, never a path that leads elsewhere.
    """
    with pytest.raises(HostNotFound):
        load_host_config(repo, host)


@pytest.mark.parametrize("name", ["install.yml", "system.yml"])
def test_load_host_config_missing_file(live_system, repo, name):
    """
    Test that a host without one of its files raises `RepoFileMissing` as a repo layout error, naming the file.
    """
    (repo / "hosts" / VALID_HOST / name).unlink()

    with pytest.raises(RepoFileMissing) as exc_info:
        load_host_config(repo, VALID_HOST)
    assert (exc_info.value.path, exc_info.value.file) == (repo, f"hosts/{VALID_HOST}/{name}")


def _append(path: Path, text: str) -> None:
    """
    Append `text` to a file of the test repo.
    """
    path.write_text(path.read_text() + text)


@pytest.mark.parametrize("name", ["install.yml", "system.yml"])
def test_load_host_config_invalid_file(live_system, repo, name):
    """
    Test that a host file that doesn't validate raises `InvalidConfig`, with its errors under its repo-relative path.
    """
    _append(repo / "hosts" / VALID_HOST / name, "bogus: 1\n")

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(repo, VALID_HOST)

    relative = f"hosts/{VALID_HOST}/{name}"
    assert list(exc_info.value.errors) == [relative]
    assert [error["loc"] for error in exc_info.value.errors[relative]] == [("bogus",)]
    assert exc_info.value.exit_code == 30


def test_load_host_config_reports_both_files(live_system, repo):
    """
    Test that both host files are validated in one pass: errors in `install.yml` don't hide those in `system.yml`.
    """
    host_dir = repo / "hosts" / VALID_HOST
    _append(host_dir / "install.yml", "bogus_install: 1\n")
    _append(host_dir / "system.yml", "bogus_system: 1\nother: 2\n")

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(repo, VALID_HOST)

    errors = exc_info.value.errors
    assert list(errors) == [f"hosts/{VALID_HOST}/install.yml", f"hosts/{VALID_HOST}/system.yml"]
    assert [len(file_errors) for file_errors in errors.values()] == [1, 2]


def test_load_host_config_unparseable_file_stops(live_system, repo):
    """
    Test that a file that can't be parsed stops at once, even when the other file has validation errors.
    """
    host_dir = repo / "hosts" / VALID_HOST
    (host_dir / "install.yml").write_text("disks: [unclosed\n")
    _append(host_dir / "system.yml", "bogus: 1\n")

    with pytest.raises(InvalidYAMLConfigFile):
        load_host_config(repo, VALID_HOST)


def test_load_host_config_invalid_manifest(repo):
    """
    Test that an invalid manifest raises `InvalidConfig` under `keystone.yml`, before reading any host.
    """
    _append(repo / "keystone.yml", "bogus: 1\n")

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(repo, "laptop")  # An unknown host: the manifest fails first
    assert list(exc_info.value.errors) == ["keystone.yml"]
