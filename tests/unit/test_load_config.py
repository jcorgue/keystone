"""
Suite of tests for loading config: single files (`load_spec_file`), files with their imports (`_read_imports`), how
their contents are combined and split between the models (`_merge`, `_combine_files`, `_read_host_files`,
`_split_config`...) and hosts of a config repo (`load_host_config`).
"""

import os
import shutil
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from keystone.contract import RepoManifest
from keystone.exceptions import (
    CheckSkipped,
    ConfigFileNotFound,
    ConfigFileNotMapping,
    ConfigOutsideHosts,
    ConflictingValues,
    DuplicateKey,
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
    _locate_error,
    _merge,
    _MergeConflict,
    _read_host_files,
    _read_imports,
    _split_config,
    load_host_config,
    load_spec_file,
)
from tests.fixtures import VALID_CONFIG_FILE, VALID_HOST, VALID_REPO, validation_errors

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def write_config(tmp_path):
    """
    Write text to a config file in a temporary directory and return its path.
    """

    def _write(content: str) -> Path:
        path = tmp_path / "keystone.yml"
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


def test_load_valid_file():
    """
    Test that a valid YAML file loads into the model it is validated against.
    """
    manifest = load_spec_file(VALID_REPO / "keystone.yml", RepoManifest)

    assert isinstance(manifest, RepoManifest)
    assert manifest.schema_version == 1


def test_load_rejects_file_of_another_model():
    """
    Test that a file validated against the wrong model fails, instead of its keys being ignored.
    """
    with pytest.raises(ValidationError) as exc_info:
        load_spec_file(VALID_CONFIG_FILE, RepoManifest)

    assert "extra_forbidden" in {error_type for _, error_type, _ in validation_errors(exc_info.value)}


def test_load_missing_file(tmp_path):
    """
    Test that a missing file raises `ConfigFileNotFound`, naming it.
    """
    path = tmp_path / "missing.yml"

    with pytest.raises(ConfigFileNotFound) as exc_info:
        load_spec_file(path, RepoManifest)
    assert exc_info.value.path == path


def test_load_directory(tmp_path):
    """
    Test that a path that can't be read as a file raises `UnreadableConfigFile`.
    """
    with pytest.raises(UnreadableConfigFile) as exc_info:
        load_spec_file(tmp_path, RepoManifest)
    assert exc_info.value.path == tmp_path
    assert exc_info.value.reason == "Is a directory"


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_load_unreadable_file(write_config):
    """
    Test that a file without read permission raises `UnreadableConfigFile`.
    """
    path = write_config("storage: {}\n")
    path.chmod(0o000)

    with pytest.raises(UnreadableConfigFile) as exc_info:
        load_spec_file(path, RepoManifest)
    assert exc_info.value.reason == "Permission denied"


@pytest.mark.parametrize(
    "content",
    [
        "storage: [unclosed\n",
        "key: value\n  bad: indent\n",
        "\tstorage: {}\n",
        # A tag that would build a Python object: rejected by the safe loader, never executed
        "storage: !!python/object/apply:os.system ['true']\n",
    ],
)
def test_load_malformed_yaml(write_config, content):
    """
    Test that a file that isn't valid YAML raises `MalformedYAMLConfigFile`, with the parser's error.
    """
    path = write_config(content)

    with pytest.raises(MalformedYAMLConfigFile) as exc_info:
        load_spec_file(path, RepoManifest)
    assert exc_info.value.path == path
    assert exc_info.value.error


@pytest.mark.parametrize(
    ("content", "key", "lines"),
    [
        pytest.param("a: 1\nb: 2\na: 3\n", "a", (1, 3), id="root"),
        pytest.param("a:\n  b: 1\n  'b': 2\n", "b", (2, 3), id="nested-and-quoted"),
        pytest.param("a: [{b: 1, b: 1}]\n", "b", (1, 1), id="same-line-and-value"),
    ],
)
def test_load_duplicate_key(write_config, content, key, lines):
    """
    Test that a key set twice in a section raises `DuplicateKey` with both lines, instead of losing the first value.
    """
    path = write_config(content)

    with pytest.raises(DuplicateKey) as exc_info:
        load_spec_file(path, RepoManifest)
    assert (exc_info.value.path, exc_info.value.key, exc_info.value.lines) == (path, key, lines)


def test_read_imports_repeated_keys_allowed(hosts_dir):
    """
    The same key in different sections isn't a duplicate, nor is overriding one that comes from a YAML merge (`<<`). A
    key that isn't a scalar is left to PyYAML, which rejects it.
    """
    config = _write(hosts_dir / "config.yml", "a: &a {x: 1}\nb: &b {<<: *a, x: 2}\nc: {<<: *b, x: 3}")

    assert _read_imports(config, hosts_dir)[config] == {"a": {"x": 1}, "b": {"x": 2}, "c": {"x": 3}}

    config.write_text("? [a]\n: 1\n")
    with pytest.raises(MalformedYAMLConfigFile):
        _read_imports(config, hosts_dir)


@pytest.mark.parametrize("content", ["", "\n", "# only a comment\n", "---\n"])
def test_load_empty_file(write_config, content):
    """
    Test that a file that is empty, or only has comments, raises `EmptyConfigFile`.
    """
    path = write_config(content)

    with pytest.raises(EmptyConfigFile) as exc_info:
        load_spec_file(path, RepoManifest)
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
        load_spec_file(path, RepoManifest)
    assert (exc_info.value.path, exc_info.value.found) == (path, found)


def test_load_invalid_config(write_config):
    """
    Test that a mapping that doesn't match the contract raises a ValidationError.
    """
    path = write_config("bogus: 1\n")

    with pytest.raises(ValidationError):
        load_spec_file(path, RepoManifest)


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
    config = _write(hosts_dir / "vm/config.yml", "imports: [parts/storage.yml]\na: 1")
    storage = _write(hosts_dir / "vm/parts/storage.yml", "imports: [extra.yml, ../../shared.yml]\nb: 2")
    extra = _write(hosts_dir / "vm/parts/extra.yml", "c: 3")
    shared = _write(hosts_dir / "shared.yml", "d: 4")

    assert _read_imports(config, hosts_dir) == {config: {"a": 1}, storage: {"b": 2}, extra: {"c": 3}, shared: {"d": 4}}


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
    [("storage.yml", "str"), ("", "NoneType"), ("{a: b}", "dict"), ("[5]", "int"), ("[[storage.yml]]", "list")],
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


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        pytest.param(("storage", "layout"), "vm/storage.yml", id="set-by-one"),
        pytest.param(("system", "timezone"), "common/config.yml", id="set-by-common"),
        pytest.param(("system", "locale"), "vm/config.yml", id="host-overrides-common"),
        pytest.param(("storage", "partitions", "root"), "vm/storage.yml", id="missing-key"),
        pytest.param(("network",), "vm/config.yml", id="missing-section"),
        pytest.param((5,), "vm/config.yml", id="number-as-a-key"),
        pytest.param((), "vm/config.yml", id="root"),
    ],
)
def test_locate_error(location, expected):
    """
    An error is blamed on the file that sets the key or, if none does, on the one with the closest section above it.
    """
    files: dict[Path, dict[Any, Any]] = {
        Path("vm/config.yml"): {"system": {"locale": "en"}, 5: 1},
        Path("vm/storage.yml"): {"storage": {"layout": "standard"}},
        Path("common/config.yml"): {"system": {"locale": "es", "timezone": "UTC"}},
    }

    assert _locate_error(location, _combined(files), files) == (Path(expected), location)


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        pytest.param(("users", 0, "name"), ("common/config.yml", ("users", 0, "name")), id="common"),
        pytest.param(("users", 1), ("vm/config.yml", ("users", 0)), id="host"),
        pytest.param(("users", 3, "groups", 1), ("vm/users.yml", ("users", 1, "groups", 1)), id="nested"),
        pytest.param(("users", 9), ("vm/config.yml", ("users", 9)), id="no-such-element"),
    ],
)
def test_locate_error_in_a_list(location, expected):
    """
    An error in an element of a list that several files add up is blamed on the one that has it, at its index there.
    """
    files: dict[Path, dict[Any, Any]] = {
        Path("vm/config.yml"): {"users": [{"name": "ana"}]},
        Path("vm/users.yml"): {"users": [{"name": "luis"}, {"name": "eva", "groups": ["wheel", 5]}]},
        Path("common/config.yml"): {"users": [{"name": 1}]},
    }

    assert _locate_error(location, _combined(files), files) == (Path(expected[0]), expected[1])


def _combined(files: dict[Path, dict[Any, Any]]) -> dict[str, Any]:
    """
    Combine the files of `vm` over the ones of `common`, by their directory, as `_read_host_files` does.
    """
    host = {file: data for file, data in files.items() if file.parts[0] == "vm"}
    common = {file: data for file, data in files.items() if file.parts[0] == "common"}
    return _merge(_combine_files(common), _combine_files(host), override=True)


def test_split_config():
    """
    `InstallSpec` only gets its own sections. Any other key, misspelled ones included, goes to `SystemSpec`, which
    rejects the unknown ones. The config isn't modified.
    """
    config = {"storage": {"layout": "standard"}, "system": {"locale": "es"}, "storge": {}}
    original = deepcopy(config)

    assert _split_config(config) == ({"storage": {"layout": "standard"}}, {"system": {"locale": "es"}, "storge": {}})
    assert _split_config({}) == ({}, {})
    assert config == original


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
    config = _write(hosts_dir / "vm/config.yml", "imports: [storage.yml]\na: 1")
    storage = _write(hosts_dir / "vm/storage.yml", "b: 2")

    assert _read_host_files(hosts_dir, "vm") == ({"a": 1, "b": 2}, {config: {"a": 1}, storage: {"b": 2}})


def test_read_host_files_over_common(hosts_dir):
    """
    The host's values win over the ones in `common`, wherever each is set, and lists add up. The host's files go first.
    """
    host = _write(hosts_dir / "vm/config.yml", "imports: [system.yml]\npackages: [vim]")
    host_system = _write(hosts_dir / "vm/system.yml", "system: {locale: en}")
    common = _write(hosts_dir / "common/config.yml", "imports: [base.yml]\nsystem: {locale: es, timezone: UTC}")
    common_base = _write(hosts_dir / "common/base.yml", "packages: [git]")

    config, files = _read_host_files(hosts_dir, "vm")

    assert config == {"system": {"locale": "en", "timezone": "UTC"}, "packages": ["git", "vim"]}
    assert list(files) == [host, host_system, common, common_base]


@pytest.mark.parametrize("content", ["", "# a: 1\n"], ids=["empty", "only-comments"])
def test_read_host_files_empty(hosts_dir, content):
    """
    The `config.yml` of `common` may be empty, as if there were none. A host's may not.
    """
    config = _write(hosts_dir / "vm/config.yml", "a: 1")
    empty = _write(hosts_dir / "common/config.yml", content)

    assert _read_host_files(hosts_dir, "vm") == ({"a": 1}, {config: {"a": 1}})

    config.write_text(content)
    empty.write_text("a: 1")
    with pytest.raises(EmptyConfigFile) as exc_info:
        _read_host_files(hosts_dir, "vm")

    assert exc_info.value.path == config


@pytest.mark.parametrize("name", ["vm", "common"])
def test_read_host_files_missing_config(hosts_dir, name):
    """
    A host needs a `config.yml`, and so does `common` if it exists: its other files would be ignored in silence.
    """
    for directory in ("vm", "common"):
        _write(hosts_dir / directory / "config.yml", "a: 1")
    (hosts_dir / name / "config.yml").rename(hosts_dir / name / "other.yml")

    with pytest.raises(RepoFileMissing) as exc_info:
        _read_host_files(hosts_dir, "vm")

    assert exc_info.value.file == f"hosts/{name}/config.yml"


@pytest.mark.parametrize("name", ["vm", "common"])
def test_read_host_files_config_outside_hosts(hosts_dir, name):
    """
    A `config.yml` can't be a symlink to a file outside `hosts/`, but it can be one to a file inside.
    """
    for directory in ("vm", "common"):
        _write(hosts_dir / directory / "config.yml", "a: 1")
    inside = _write(hosts_dir / "shared.yml", "a: 2")
    outside = _write(hosts_dir.parent / "outside.yml", "a: 3")
    link = hosts_dir / name / "config.yml"
    link.unlink()

    link.symlink_to(inside)
    assert inside in _read_host_files(hosts_dir, "vm")[1]

    link.unlink()
    link.symlink_to(outside)
    with pytest.raises(ConfigOutsideHosts) as exc_info:
        _read_host_files(hosts_dir, "vm")

    assert (exc_info.value.path, exc_info.value.target) == (link, outside)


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
        _read_host_files(hosts_dir, "vm")

    assert (exc_info.value.key_path, exc_info.value.files) == (("a",), [config, other])


# ----------------------
# Tests - load_host_config
# ----------------------


def test_load_host_config_valid(live_system):
    """
    Test that a host of a valid repo loads into its two specs, fully validated.
    """
    install, system = load_host_config(VALID_REPO, VALID_HOST)

    assert install.storage.disk == "/dev/vda"
    assert system.system.user.name == "tester"
    live_system.disk_exists.assert_called_once()


def test_load_host_config_runs_full_validation_by_default(live_system):
    """
    Test that the live-system checks run unless schema-only is requested.
    """
    live_system.disk_exists.return_value = False

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(VALID_REPO, VALID_HOST)

    errors = exc_info.value.errors[f"hosts/{VALID_HOST}/config.yml"]
    assert [error["type"] for error in errors] == ["disk_not_found"]


def test_load_host_config_schema_only(live_system):
    """
    Test that `schema_only=True` skips the live-system checks of both specs.
    """
    live_system.disk_exists.return_value = False
    live_system.locale_exists.return_value = False

    load_host_config(VALID_REPO, VALID_HOST, schema_only=True)

    live_system.disk_exists.assert_not_called()


def test_load_host_config_warn_unchecked(live_system):
    """
    Test that with `warn_unchecked` a probe that fails skips its check with a warning instead of stopping.
    """
    live_system.list_volume_groups.side_effect = ProbeFailed(["pvs"], 5, "Permission denied")

    with pytest.warns(CheckSkipped):
        load_host_config(VALID_REPO, VALID_HOST, warn_unchecked=True)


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


def test_load_host_config_common_is_not_a_host(repo):
    """
    Test that `common` can't be selected as a host, nor is it offered as one.
    """
    (repo / "hosts/common").mkdir()

    with pytest.raises(HostNotFound) as exc_info:
        load_host_config(repo, "common")

    assert exc_info.value.available == [VALID_HOST]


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


def test_load_host_config_missing_file(repo):
    """
    Test that a host without `config.yml` raises `RepoFileMissing` as a repo layout error, naming the file.
    """
    (repo / "hosts" / VALID_HOST / "config.yml").unlink()

    with pytest.raises(RepoFileMissing) as exc_info:
        load_host_config(repo, VALID_HOST)
    assert (exc_info.value.path, exc_info.value.file) == (repo, f"hosts/{VALID_HOST}/config.yml")


def _append(path: Path, text: str) -> None:
    """
    Append `text` to a file of the test repo.
    """
    path.write_text(path.read_text() + text)


def test_load_host_config_over_common(live_system, repo):
    """
    Test that the specs come from the host's config, split in several files, on top of the one in `common`.
    """
    host_dir = repo / "hosts" / VALID_HOST
    _append(host_dir / "config.yml", "imports: [packages.yml]\n")
    _write(host_dir / "packages.yml", "packages: {extra: [vim]}")
    _write(repo / "hosts/common/config.yml", "network: {hostname: shared, domain: lan}\npackages: {extra: [git]}")

    _, system = load_host_config(repo, VALID_HOST)

    assert (system.network.hostname, system.network.domain) == ("keystone", "lan")
    assert system.packages.extra == ["git", "vim"]


def test_load_host_config_common_with_two_hosts(live_system, repo):
    """
    Test that each host gets its own values on top of the ones in `common`, `null` included, and none of the other's.
    """
    _write(
        repo / "hosts/common/config.yml",
        "network: {domain: lan}\nsystem: {locale: fr_FR.UTF-8, keymap: fr}\npackages: {extra: [git]}",
    )
    shutil.copytree(repo / "hosts" / VALID_HOST, repo / "hosts/laptop")
    own_values = {
        VALID_HOST: "network: {domain: null}\npackages: {extra: [vim]}",
        "laptop": "system: {locale: es_ES.UTF-8}\npackages: {extra: [htop]}",
    }
    for host, content in own_values.items():
        _append(repo / "hosts" / host / "config.yml", "imports: [own.yml]\n")
        _write(repo / "hosts" / host / "own.yml", content)

    specs = {host: load_host_config(repo, host)[1] for host in own_values}

    values = {
        host: (spec.network.domain, spec.system.locale, spec.system.keymap, spec.packages.extra)
        for host, spec in specs.items()
    }
    assert values == {
        VALID_HOST: (None, "fr_FR.UTF-8", "fr", ["git", "vim"]),
        "laptop": ("lan", "es_ES.UTF-8", "fr", ["git", "htop"]),
    }


def test_load_host_config_reports_every_file(live_system, repo):
    """
    Test that every error of both specs is reported in one pass, under the repo-relative path of the file it comes from.
    """
    host = f"hosts/{VALID_HOST}"
    _append(repo / host / "config.yml", "imports: [other.yml]\ndisk: 1\n")
    _write(repo / host / "other.yml", "storage: {bogus: 1}\nsecurity: {bogus: 1}")
    _write(repo / "hosts/common/config.yml", "desktop: {environment: bogus}")

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(repo, VALID_HOST)

    locations = {file: {error["loc"] for error in errors} for file, errors in exc_info.value.errors.items()}
    assert locations == {
        f"{host}/config.yml": {("disk",)},
        f"{host}/other.yml": {("storage", "bogus"), ("security", "bogus")},
        "hosts/common/config.yml": {("desktop", "environment")},
    }
    assert exc_info.value.exit_code == 30


def test_load_host_config_list_error(repo):
    """
    Test that an error in a list that adds up is reported where the user wrote it: the file and the index in it.
    """
    host_dir = repo / "hosts" / VALID_HOST
    _append(host_dir / "config.yml", "imports: [other.yml]\npackages: {extra: [git, vim]}\n")
    _write(host_dir / "other.yml", "packages: {extra: [htop, 5]}")

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(repo, VALID_HOST, schema_only=True)

    locations = {file: [error["loc"] for error in errors] for file, errors in exc_info.value.errors.items()}
    assert locations == {f"hosts/{VALID_HOST}/other.yml": [("packages", "extra", 1)]}


def test_load_host_config_missing_section(repo):
    """
    Test that a section that no file has is reported under the host's `config.yml`.
    """
    config = repo / "hosts" / VALID_HOST / "config.yml"
    config.write_text("imports: [other.yml]\n")
    _write(config.parent / "other.yml", "network: {}")

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(repo, VALID_HOST, schema_only=True)

    errors = exc_info.value.errors[f"hosts/{VALID_HOST}/config.yml"]
    assert list(exc_info.value.errors) == [f"hosts/{VALID_HOST}/config.yml"]
    assert [(error["loc"], error["type"]) for error in errors] == [(("storage",), "missing"), (("system",), "missing")]


def test_load_host_config_through_a_symlink(repo, tmp_path):
    """
    Test that a repo reached through a symlink reports its files relative to the repo, as any other.
    """
    _append(repo / "hosts" / VALID_HOST / "config.yml", "bogus: 1\n")
    link = tmp_path / "link"
    link.symlink_to(repo)

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(link, VALID_HOST, schema_only=True)

    assert list(exc_info.value.errors) == [f"hosts/{VALID_HOST}/config.yml"]


def test_load_host_config_unparseable_file_stops(repo):
    """
    Test that a file that can't be parsed stops at once, even when another has validation errors.
    """
    host_dir = repo / "hosts" / VALID_HOST
    _append(host_dir / "config.yml", "imports: [other.yml]\nbogus: 1\n")
    _write(host_dir / "other.yml", "storage: [unclosed\n")

    with pytest.raises(InvalidYAMLConfigFile) as exc_info:
        load_host_config(repo, VALID_HOST)

    assert exc_info.value.path == host_dir / "other.yml"


def test_load_host_config_invalid_manifest(repo):
    """
    Test that an invalid manifest raises `InvalidConfig` under `keystone.yml`, before reading any host.
    """
    _append(repo / "keystone.yml", "bogus: 1\n")

    with pytest.raises(InvalidConfig) as exc_info:
        load_host_config(repo, "laptop")  # An unknown host: the manifest fails first
    assert list(exc_info.value.errors) == ["keystone.yml"]
