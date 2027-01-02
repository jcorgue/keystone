"""
Suite of tests for `scaffold`: the config repo `keystone init` generates from the templates.
"""

import errno
import os
from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import pytest
from packaging.version import Version
from passlib.handlers.sha2_crypt import sha512_crypt

from keystone import scaffold
from keystone.__version__ import __version__
from keystone.contract import CONFIG_SCHEMA_VERSION, DriversModeEnum, RepoManifest, check_manifest
from keystone.exceptions import (
    GitFailed,
    IncompatibleKeystoneVersion,
    InvalidConfig,
    ManifestAlreadyExists,
    RepoNotWritten,
    RepoPathNotEmpty,
)
from keystone.loader import load_host_config, load_spec_file
from keystone.scaffold import RepoAnswers
from tests.fixtures import ConfigOrigin

ANSWERS = RepoAnswers(
    host="laptop",
    disk="/dev/nvme0n1",
    hostname="workstation",
    user="alice",
    password_hash="$6$rounds=656000$salt$hash",
    time_region="America/Argentina/Buenos_Aires",
    keymap="de-latin1",
    video_mode=DriversModeEnum.AUTO,
)

# ----------------------
# Fixtures
# ----------------------


def _render_into(path: Path, answers: RepoAnswers = ANSWERS) -> Path:
    """
    Render a repo into a directory, without git, and return the directory.
    """
    for relative, content in scaffold._render_repo(answers).items():
        (path / relative).parent.mkdir(parents=True, exist_ok=True)
        (path / relative).write_text(content)
    return path


@pytest.fixture
def rendered(tmp_path) -> Path:
    """
    The default answers rendered into a directory, without git.
    """
    return _render_into(tmp_path)


# ----------------------
# Tests - minimum_keystone and hash_password
# ----------------------


@pytest.mark.parametrize(
    "version, expected",
    [("0.1.0", ">=0.1"), ("0.3.7", ">=0.3"), ("1.2.0", ">=1.2"), ("2.0.0rc1", ">=2.0")],
)
def test_minimum_keystone(version, expected):
    """
    Test that a new repo requires the minor release that creates it.
    """
    assert scaffold.minimum_keystone(version) == expected


def test_hash_password():
    """
    Test that the hash is SHA-512 crypt, verifies against the password and is salted differently every time.
    """
    first, second = scaffold.hash_password("s3cret"), scaffold.hash_password("s3cret")

    assert first.startswith("$6$")
    assert sha512_crypt.verify("s3cret", first)
    assert not sha512_crypt.verify("other", first)
    assert first != second


def test_hash_matches_openssl():
    """
    Test that the hash is the standard SHA-crypt that glibc checks at login: same output as `openssl passwd -6`.
    """
    expected = "$6$saltsalt$TVLlQcbpFVof5W3Yz4DTP6gRstiNuHwwTt6GLc1E5n0U0aDehy0S5knV8wiOQSpT0Y77vwPZN.Pq.H91p5hVO1"
    assert sha512_crypt.verify("secret", expected)
    # `using()` returns a subclass of `sha512_crypt`; passlib is untyped, so pyright infers an abstract class instead
    hasher = cast(type[sha512_crypt], sha512_crypt.using(salt="saltsalt", rounds=5000))
    assert hasher.hash("secret") == expected


# ----------------------
# Tests - _render_repo
# ----------------------


def test_render_repo_layout():
    """
    Test that the repo holds the manifest and the host's config.
    """
    assert set(scaffold._render_repo(ANSWERS)) == {
        Path("keystone.yml"),
        Path("hosts/laptop/config.yml"),
    }


@pytest.mark.parametrize("video_mode", [DriversModeEnum.AUTO, DriversModeEnum.NONE])
def test_render_repo_validates(tmp_path, video_mode):
    """
    Test that the rendered repo validates without edits.
    """
    _render_into(tmp_path, replace(ANSWERS, video_mode=video_mode))

    _, system = load_host_config(tmp_path, "laptop", schema_only=True)
    assert system.packages.video_drivers.mode == video_mode


@pytest.mark.parametrize("later", ["patch", "minor", "major"])
def test_render_repo_works_with_later_keystone(monkeypatch, rendered, later):
    """
    Test that a new repo is still accepted after keystone is updated, and not by an older one (ADR-0016).
    """
    manifest = load_spec_file(rendered / "keystone.yml", RepoManifest)
    v = Version(__version__)
    updated = {
        "patch": f"{v.major}.{v.minor}.{v.micro + 1}",
        "minor": f"{v.major}.{v.minor + 1}.0",
        "major": f"{v.major + 1}.0.0",
    }

    monkeypatch.setattr("keystone.contract.__version__", updated[later])
    check_manifest(manifest)

    monkeypatch.setattr("keystone.contract.__version__", "0.0.1")
    with pytest.raises(IncompatibleKeystoneVersion):
        check_manifest(manifest)


def test_render_repo_values(rendered):
    """
    Test that every answer lands where it belongs, and the defaults of the disk template.
    """
    manifest = load_spec_file(rendered / "keystone.yml", RepoManifest)
    install, system = load_host_config(rendered, "laptop", schema_only=True)

    assert manifest.schema_version == CONFIG_SCHEMA_VERSION
    assert manifest.keystone == scaffold.minimum_keystone()

    storage = install.storage
    assert (storage.disk, storage.layout) == ("/dev/nvme0n1", "lvm")
    assert storage.partitions.model_dump() == {
        "boot": "512 MiB",
        "swap": "8192 MiB",
        "root": "40960 MiB",
        "var": None,
        "home": "100%FREE",
    }
    assert storage.encryption.enabled is False

    assert system.network.hostname == "workstation"
    assert system.network.wifi.enabled is False
    assert (system.system.user.name, system.system.user.password) == ("alice", "$6$rounds=656000$salt$hash")
    assert (system.system.time_region, system.system.keymap) == ("America/Argentina/Buenos_Aires", "de-latin1")


def test_render_repo_quotes_yaml_lookalikes(tmp_path):
    """
    Test that values YAML would read as another type stay strings: a keymap `no` is not false.
    """
    _render_into(tmp_path, replace(ANSWERS, keymap="no", hostname="1234"))

    _, system = load_host_config(tmp_path, "laptop", schema_only=True)
    assert (system.system.keymap, system.network.hostname) == ("no", "1234")


def test_render_repo_names_the_host(rendered):
    """
    Test that the header of the config names the host's own path.
    """
    assert (rendered / "hosts/laptop/config.yml").read_text().startswith("# keystone - hosts/laptop/config.yml\n")


# ----------------------
# Tests - write_manifest
# ----------------------


def test_write_manifest(tmp_path):
    """
    Test that the manifest is the one a new repo gets, and is the only thing written next to what was there.
    """
    (tmp_path / "notes.txt").write_text("mine")

    scaffold.write_manifest(tmp_path)

    assert (tmp_path / "keystone.yml").read_text() == scaffold._render_repo(ANSWERS)[Path("keystone.yml")]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keystone.yml", "notes.txt"]
    assert (tmp_path / "notes.txt").read_text() == "mine"


def test_write_manifest_keeps_an_existing_one(tmp_path):
    """
    Test that a manifest that is already there is refused and left as it is.
    """
    manifest = tmp_path / "keystone.yml"
    manifest.write_text("mine")

    with pytest.raises(ManifestAlreadyExists) as exc_info:
        scaffold.write_manifest(tmp_path)
    assert exc_info.value.path == manifest
    assert manifest.read_text() == "mine"


def test_write_manifest_broken_symlink(tmp_path):
    """
    Test that a manifest that is a broken symlink counts as existing: its target, outside the repo, is not created.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "keystone.yml").symlink_to(tmp_path / "elsewhere.yml")

    with pytest.raises(ManifestAlreadyExists):
        scaffold.write_manifest(repo)
    assert not (tmp_path / "elsewhere.yml").exists()


def test_write_manifest_refused(tmp_path):
    """
    Test that a write the system refuses (here, the directory is missing) names the file and the reason.
    """
    with pytest.raises(RepoNotWritten) as exc_info:
        scaffold.write_manifest(tmp_path / "missing")
    assert exc_info.value.path == tmp_path / "missing" / "keystone.yml"
    assert exc_info.value.reason == os.strerror(errno.ENOENT)


def test_write_manifest_leaves_nothing_half_written(monkeypatch, tmp_path):
    """
    Test that a manifest created but not written (a full disk) is removed, so the next try doesn't find it there.
    """

    def _open_on_full_disk(path: Path, mode: str) -> MagicMock:
        path.touch(exist_ok=False)
        file = MagicMock()
        file.__enter__.return_value.write.side_effect = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        file.__exit__.return_value = False
        return file

    # Rendering opens the template with the same `Path.open` that fails here
    monkeypatch.setattr(scaffold, "_render_manifest", lambda: "schema_version: 1\n")
    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", _open_on_full_disk)
        with pytest.raises(RepoNotWritten) as exc_info:
            scaffold.write_manifest(tmp_path)
    assert exc_info.value.reason == os.strerror(errno.ENOSPC)
    assert list(tmp_path.iterdir()) == []


# ----------------------
# Tests - check_target
# ----------------------


@pytest.mark.parametrize("target", ["new", "a/b/new", "empty", "."])
def test_check_target(monkeypatch, tmp_path, target):
    """
    Test that a new path, with or without its parents, and an empty directory are accepted, and nothing is left behind.
    """
    monkeypatch.chdir(tmp_path)
    if target == "empty":
        Path("empty").mkdir()
    before = list(tmp_path.iterdir())

    scaffold.check_target(Path(target))

    assert list(tmp_path.iterdir()) == before


def test_check_target_under_a_file(tmp_path):
    """
    Test that a path whose closest existing parent can't hold anything is refused, with the system's reason.
    """
    (tmp_path / "file").write_text("mine")
    path = tmp_path / "file" / "a" / "new"

    with pytest.raises(RepoNotWritten) as exc_info:
        scaffold.check_target(path)
    assert exc_info.value.path == path
    assert exc_info.value.reason == os.strerror(errno.ENOTDIR)


# ----------------------
# Tests - create_repo
# ----------------------


@pytest.mark.parametrize("exists", [False, True])
def test_create_repo(real_git, tmp_path, exists):
    """
    Test that the repo is created, committed and clean, into a new path or an empty directory, with nothing left
    next to it.
    """
    path = tmp_path / "config"
    if exists:
        path.mkdir()

    scaffold.create_repo(path, ANSWERS)

    load_host_config(path, "laptop", schema_only=True)
    assert real_git(path, "log", "--format=%an|%s") == "keystone|Initial commit"
    assert real_git(path, "status", "--porcelain") == ""
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config"]


def test_create_repo_creates_parents(real_git, tmp_path):
    """
    Test that missing parent directories are created.
    """
    scaffold.create_repo(tmp_path / "a" / "b" / "config", ANSWERS)
    assert (tmp_path / "a" / "b" / "config" / "keystone.yml").is_file()


def test_create_repo_fills_the_current_directory(real_git, monkeypatch, tmp_path):
    """
    Test that `.` is filled, not replaced by another directory, which would leave the user's shell in a deleted one.
    """
    monkeypatch.chdir(tmp_path)
    inode = tmp_path.stat().st_ino

    scaffold.create_repo(Path(), ANSWERS)

    assert tmp_path.stat().st_ino == inode
    assert sorted(p.name for p in Path().iterdir()) == [".git", "hosts", "keystone.yml"]
    assert real_git(tmp_path, "status", "--porcelain") == ""


def test_create_repo_through_a_symlink(real_git, tmp_path):
    """
    Test that a symlink to an empty directory is followed, and kept.
    """
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to("real")

    scaffold.create_repo(tmp_path / "link", ANSWERS)

    assert (tmp_path / "link").is_symlink()
    load_host_config(tmp_path / "real", "laptop", schema_only=True)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_create_repo_only_writes_inside_an_existing_directory(real_git, tmp_path):
    """
    Test that an empty directory is enough, even if its parent isn't writable: nothing is created next to it.
    """
    path = tmp_path / "config"
    path.mkdir()
    tmp_path.chmod(0o555)
    try:
        scaffold.create_repo(path, ANSWERS)
    finally:
        tmp_path.chmod(0o755)

    load_host_config(path, "laptop", schema_only=True)


def test_create_repo_write_fails(monkeypatch, tmp_path):
    """
    Test that a write refused after the check (a full disk) names the path and the reason, and leaves nothing behind.
    """
    full = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    monkeypatch.setattr(scaffold, "init_repo", MagicMock(side_effect=full))

    with pytest.raises(RepoNotWritten) as exc_info:
        scaffold.create_repo(tmp_path / "config", ANSWERS)
    assert exc_info.value.path == tmp_path / "config"
    assert exc_info.value.reason == os.strerror(errno.ENOSPC)
    assert list(tmp_path.iterdir()) == []


def test_create_repo_invalid_template(real_git, monkeypatch, tmp_path):
    """
    Test that a template out of sync with the contract fails before anything is committed or left behind.
    """
    rendered = scaffold._render_repo(ANSWERS)
    rendered[Path("hosts/laptop/config.yml")] += "unknown_section: true\n"
    monkeypatch.setattr(scaffold, "_render_repo", lambda answers: rendered)

    with pytest.raises(InvalidConfig):
        scaffold.create_repo(tmp_path / "config", ANSWERS)
    assert list(tmp_path.iterdir()) == []


def test_create_repo_git_fails(monkeypatch, tmp_path):
    """
    Test that a git failure leaves nothing behind.
    """

    def _fail(path: Path, message: str) -> None:
        raise GitFailed(["git", "init"], 128, "fatal: cannot create\n", f"create a repo in '{path}'")

    monkeypatch.setattr(scaffold, "init_repo", _fail)

    with pytest.raises(GitFailed):
        scaffold.create_repo(tmp_path / "config", ANSWERS)
    assert list(tmp_path.iterdir()) == []


def test_create_repo_refuses_content(config_origin: ConfigOrigin):
    """
    Test that a directory with content is never replaced.
    """
    with pytest.raises(RepoPathNotEmpty):
        scaffold.create_repo(config_origin.path, ANSWERS)
    assert (config_origin.path / "marker").read_text() == "main"
