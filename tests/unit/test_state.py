"""
Suite of tests for the state file in `state`: its models, how a state is built and extended, and how it is written
and read.
"""

import errno
import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from keystone import state as state_module
from keystone.__version__ import __version__
from keystone.exceptions import StateMissing, StateNotWritten, StateTooNew, StateUnreadable
from keystone.state import (
    STATE_PATH,
    STATE_PATH_BAK,
    AuthorizedKey,
    Generation,
    InstalledDisk,
    InstallRecord,
    Managed,
    State,
)
from tests.fixtures import STATE_V1, validation_errors

_GPT_PTUUID = "5f3c9a1e-7b2d-4e8f-9c61-0a4d2b7e1f33"
_COMMIT = "3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a39"
_OTHER_COMMIT = "9b8a7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a0b"


# ----------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------


@pytest.fixture
def managed() -> Managed:
    return Managed(
        packages=["git", "zsh"],
        services=["sshd"],
        authorized_keys=[AuthorizedKey(user="alice", key="ssh-ed25519 A")],
        files=[Path("/etc/NetworkManager/system-connections/home.nmconnection")],
    )


@pytest.fixture
def install_record() -> InstallRecord:
    return InstallRecord(
        snapshot={"storage": {"layout": "lvm"}},
        disk=InstalledDisk(ptuuid=_GPT_PTUUID, stable_path="/dev/disk/by-id/nvme-test"),
        user="alice",
    )


@pytest.fixture
def state(install_record, managed) -> State:
    return State.new(install_record, managed, _COMMIT)


@pytest.fixture
def system_root(tmp_path, monkeypatch) -> Path:
    """
    A temporary root standing in for the running system's `/`, where `State.read` looks.
    """
    monkeypatch.setattr(state_module, "_SYSTEM_ROOT", tmp_path)
    return tmp_path


def _files_in(directory: Path) -> list[str]:
    """
    Return the names of the files in a directory, sorted, to check `write` leaves no temporary file behind.
    """
    return sorted(path.name for path in directory.iterdir())


def _generation(number: int, managed: Managed) -> dict:
    """
    Return the data of a generation with the given number, to build a `State` from.
    """
    return {
        "number": number,
        "commit": _COMMIT,
        "keystone_version": "0.1.0",
        "applied_at": datetime(2026, 12, 20, tzinfo=UTC),
        "managed": managed,
    }


# ----------------------------------------------------------------------
# Managed
# ----------------------------------------------------------------------


def test_managed_sorts_and_deduplicates():
    managed = Managed(
        packages=["zsh", "git", "zsh"],
        services=["sshd", "gdm"],
        authorized_keys=[
            AuthorizedKey(user="tester", key="ssh-ed25519 B"),
            AuthorizedKey(user="root", key="ssh-ed25519 A"),
            AuthorizedKey(user="tester", key="ssh-ed25519 B"),
        ],
        files=[Path("/etc/b"), Path("/etc/a"), Path("/etc/b")],
    )

    assert managed.packages == ["git", "zsh"]
    assert managed.services == ["gdm", "sshd"]
    assert managed.authorized_keys == [
        AuthorizedKey(user="root", key="ssh-ed25519 A"),
        AuthorizedKey(user="tester", key="ssh-ed25519 B"),
    ]
    assert managed.files == [Path("/etc/a"), Path("/etc/b")]


def test_managed_equal_whatever_the_order():
    keys = [AuthorizedKey(user="root", key="ssh-ed25519 A"), AuthorizedKey(user="tester", key="ssh-ed25519 B")]
    first = Managed(packages=["git", "zsh"], services=["gdm", "sshd"], authorized_keys=keys, files=[])
    second = Managed(packages=["zsh", "git"], services=["sshd", "gdm"], authorized_keys=keys[::-1], files=[])

    assert first == second
    assert first.model_dump_json() == second.model_dump_json()


def test_managed_read_back_from_json():
    managed = Managed(packages=["git"], services=[], authorized_keys=[], files=[Path("/etc/a")])

    assert Managed.model_validate_json(managed.model_dump_json()) == managed


# ----------------------------------------------------------------------
# Models
# ----------------------------------------------------------------------


@pytest.mark.parametrize("ptuuid", [_GPT_PTUUID, "c6c05edf"])
def test_installed_disk_accepts_gpt_and_mbr_identifiers(ptuuid):
    assert InstalledDisk(ptuuid=ptuuid, stable_path="/dev/vda").ptuuid == ptuuid


@pytest.mark.parametrize("ptuuid", [_GPT_PTUUID.upper(), "0xc6c05edf", "c6c05ed", ""])
def test_installed_disk_refuses_other_identifiers(ptuuid):
    with pytest.raises(ValidationError) as excinfo:
        InstalledDisk(ptuuid=ptuuid, stable_path="/dev/vda")

    assert [(loc, kind) for loc, kind, _ in validation_errors(excinfo.value)] == [
        (("ptuuid",), "string_pattern_mismatch")
    ]


def test_state_models_refuse_unknown_fields(managed):
    with pytest.raises(ValidationError) as excinfo:
        Managed.model_validate({**managed.model_dump(), "groups": ["wheel"]})

    assert [(loc, kind) for loc, kind, _ in validation_errors(excinfo.value)] == [(("groups",), "extra_forbidden")]


def test_generation_needs_a_time_zone(managed):
    with pytest.raises(ValidationError) as excinfo:
        Generation.model_validate({**_generation(1, managed), "applied_at": datetime(2026, 12, 20)})

    assert [(loc, kind) for loc, kind, _ in validation_errors(excinfo.value)] == [(("applied_at",), "timezone_aware")]


def test_state_needs_a_generation(install_record):
    with pytest.raises(ValidationError) as excinfo:
        State(state_version=1, install=install_record, generations=[])

    assert [(loc, kind) for loc, kind, _ in validation_errors(excinfo.value)] == [(("generations",), "too_short")]


@pytest.mark.parametrize("numbers, number, previous", [([2, 1], 1, 2), ([1, 1], 1, 1), ([1, 2, 2], 2, 2)])
def test_state_refuses_generation_numbers_that_dont_grow(install_record, managed, numbers, number, previous):
    generations = [_generation(n, managed) for n in numbers]

    with pytest.raises(ValidationError) as excinfo:
        State.model_validate({"state_version": 1, "install": install_record, "generations": generations})

    assert validation_errors(excinfo.value) == [
        ((), "generation_number_not_increasing", {"number": number, "previous": previous})
    ]


def test_state_accepts_gaps_between_generation_numbers(install_record, managed):
    """
    Test that the numbers only need to grow: the generations dropped past the last 20 leave the first one above 1.
    """
    generations = [_generation(n, managed) for n in (6, 9)]

    state = State.model_validate({"state_version": 1, "install": install_record, "generations": generations})

    assert [generation.number for generation in state.generations] == [6, 9]


# ----------------------------------------------------------------------
# Building and extending
# ----------------------------------------------------------------------


def test_new_state_has_generation_one(install_record, managed):
    before = datetime.now(UTC)

    state = State.new(install_record, managed, _COMMIT)

    assert (state.state_version, state.install) == (1, install_record)
    [generation] = state.generations
    assert (generation.number, generation.commit, generation.managed) == (1, _COMMIT, managed)
    assert generation.keystone_version == __version__
    assert before <= generation.applied_at <= datetime.now(UTC)
    assert generation.applied_at.utcoffset() == timedelta(0)


def test_with_generation_adds_the_next_one(state, managed):
    other = managed.model_copy(update={"packages": ["git", "ripgrep", "zsh"]})

    extended = state.with_generation(other, _OTHER_COMMIT)

    assert extended.install == state.install
    assert [generation.number for generation in extended.generations] == [1, 2]
    assert (extended.generations[-1].commit, extended.generations[-1].managed) == (_OTHER_COMMIT, other)


def test_with_generation_leaves_the_state_unchanged(state, managed):
    before = state.model_copy(deep=True)

    state.with_generation(managed, _OTHER_COMMIT)

    assert state == before


def test_with_generation_keeps_the_last_twenty(state, managed):
    for _ in range(24):
        state = state.with_generation(managed, _OTHER_COMMIT)

    assert [generation.number for generation in state.generations] == list(range(6, 26))


def test_unchanged_when_commit_and_managed_equal_the_last(state, managed):
    reordered = Managed(
        packages=managed.packages[::-1],
        services=managed.services,
        authorized_keys=managed.authorized_keys,
        files=managed.files,
    )

    assert state.is_unchanged(managed, _COMMIT)
    assert state.is_unchanged(reordered, _COMMIT)


def test_changed_when_the_commit_differs(state, managed):
    assert not state.is_unchanged(managed, _OTHER_COMMIT)


def test_changed_when_managed_differs_with_the_same_commit(state, managed):
    """
    Test that the same commit doesn't mean nothing changed: a new keystone or other hardware changes `managed`.
    """
    other = managed.model_copy(update={"packages": [*managed.packages, "nvidia-utils"]})

    assert not state.is_unchanged(other, _COMMIT)


# ----------------------------------------------------------------------
# Writing
# ----------------------------------------------------------------------


def test_write_creates_the_file_root_only(state, tmp_path):
    state.write(tmp_path)

    path = tmp_path / STATE_PATH
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert State.model_validate_json(path.read_text()) == state
    assert _files_in(path.parent) == ["state.json"]


def test_write_keeps_the_previous_state(state, managed, tmp_path):
    state.write(tmp_path)
    extended = state.with_generation(managed, _OTHER_COMMIT)

    extended.write(tmp_path)

    assert State.model_validate_json((tmp_path / STATE_PATH).read_text()) == extended
    assert State.model_validate_json((tmp_path / STATE_PATH_BAK).read_text()) == state
    assert _files_in(tmp_path / STATE_PATH.parent) == ["state.json", "state.json.bak"]


def test_write_failure_leaves_the_previous_state(state, managed, tmp_path, monkeypatch):
    state.write(tmp_path)
    previous = (tmp_path / STATE_PATH).read_bytes()

    def full_disk(fd: int) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(state_module.os, "fsync", full_disk)

    with pytest.raises(StateNotWritten) as excinfo:
        state.with_generation(managed, _OTHER_COMMIT).write(tmp_path)

    assert (excinfo.value.path, excinfo.value.reason) == (tmp_path / STATE_PATH, os.strerror(errno.ENOSPC))
    assert (tmp_path / STATE_PATH).read_bytes() == previous
    assert _files_in(tmp_path / STATE_PATH.parent) == ["state.json"]


# ----------------------------------------------------------------------
# Reading
# ----------------------------------------------------------------------


def test_read_returns_what_was_written(state, system_root):
    state.write(system_root)

    assert State.read() == state


def test_read_never_changes_the_file(state, system_root):
    state.write(system_root)
    path = system_root / STATE_PATH
    before = (path.read_bytes(), path.stat().st_mtime_ns)

    State.read()

    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_read_sample_v1_state(system_root):
    """
    Test that the state keystone 0.1 writes stays readable (ADR-0011).
    """
    path = system_root / STATE_PATH
    path.parent.mkdir(parents=True)
    shutil.copy(STATE_V1, path)

    state = State.read()

    assert (state.install.user, state.install.disk.ptuuid) == ("alice", _GPT_PTUUID)
    assert [generation.number for generation in state.generations] == [1, 2]
    assert "ripgrep" in state.generations[-1].managed.packages


def test_read_without_state(system_root):
    with pytest.raises(StateMissing) as excinfo:
        State.read()

    assert excinfo.value.path == system_root / STATE_PATH


def test_read_state_that_cant_be_read(system_root):
    (system_root / STATE_PATH).mkdir(parents=True)

    with pytest.raises(StateUnreadable) as excinfo:
        State.read()

    assert (excinfo.value.path, excinfo.value.reason) == (system_root / STATE_PATH, os.strerror(errno.EISDIR))


@pytest.mark.parametrize("content", ["", "{", "[1, 2]", '"state"'])
def test_read_state_that_isnt_a_json_object(system_root, content):
    path = system_root / STATE_PATH
    path.parent.mkdir(parents=True)
    path.write_text(content)

    with pytest.raises(StateUnreadable) as excinfo:
        State.read()

    assert excinfo.value.path == path


def test_read_state_from_a_newer_keystone(state, system_root):
    path = system_root / STATE_PATH
    state.write(system_root)
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, "state_version": 2, "new_field": True}))

    with pytest.raises(StateTooNew) as excinfo:
        State.read()

    assert (excinfo.value.found, excinfo.value.supported, excinfo.value.installed) == (2, 1, __version__)


@pytest.mark.parametrize(
    "change, field",
    [
        ({"generations": []}, "generations"),
        ({"state_version": "1"}, "state_version"),
        ({"state_version": 0}, "state_version"),
        ({"install": None}, "install"),
    ],
)
def test_read_state_that_doesnt_match_the_models(state, system_root, change, field):
    path = system_root / STATE_PATH
    state.write(system_root)
    path.write_text(json.dumps({**json.loads(path.read_text()), **change}))

    with pytest.raises(StateUnreadable) as excinfo:
        State.read()

    assert excinfo.value.reason.startswith(f"{field}:")


def test_read_state_without_a_version(state, system_root):
    path = system_root / STATE_PATH
    state.write(system_root)
    data = json.loads(path.read_text())
    del data["state_version"]
    path.write_text(json.dumps(data))

    with pytest.raises(StateUnreadable) as excinfo:
        State.read()

    assert excinfo.value.reason.startswith("state_version:")


# ----------------------------------------------------------------------
# Migrations
# ----------------------------------------------------------------------


def test_every_older_version_has_a_migration():
    assert set(state_module._MIGRATIONS) == set(range(state_module._FIRST_STATE_VERSION, state_module._STATE_VERSION))


def test_migrations_run_in_order_from_the_version_read(monkeypatch):
    monkeypatch.setattr(state_module, "_STATE_VERSION", 3)
    monkeypatch.setattr(
        state_module,
        "_MIGRATIONS",
        {
            1: lambda data: {**data, "steps": [*data["steps"], 1]},
            2: lambda data: {**data, "steps": [*data["steps"], 2]},
        },
    )

    assert state_module._migrate({"steps": []}, 1) == {"steps": [1, 2]}
    assert state_module._migrate({"steps": []}, 2) == {"steps": [2]}
    assert state_module._migrate({"steps": []}, 3) == {"steps": []}
    assert state_module._migrate({"steps": []}, 0) == {"steps": []}
