"""
Suite of tests for `keystone init`: the questions, the generated repo and the messages around it.
"""

import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from click.testing import Result
from typer.testing import CliRunner

from keystone.__version__ import __version__
from keystone.cli.main import app
from keystone.contract import InstallSpec, SystemSpec
from keystone.loader import load_host_config
from keystone.probe import Disk
from tests.fixtures import GIB

VDA = Disk(path="/dev/vda", size=64 * GIB, model=None)
NVME = Disk(path="/dev/nvme0n1", size=512 * GIB, model="Samsung SSD 980")

ANSWERS = "alice\ns3cret\ns3cret\n\n1\n\n\n"
"""User, password twice, hostname (default), disk 1, timezone (default), keymap (default)."""

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def init_env(live_system, real_git, monkeypatch) -> SimpleNamespace:
    """
    Mock what `init` reads from this machine: one disk without a stable link, a timezone, no keymap, off the ISO. The
    contract probes come from `live_system`; git is real, on files under `tmp_path`. Hashing is replaced by a fast fake.
    """
    env = SimpleNamespace(
        list_disks=MagicMock(return_value=[VDA]),
        disk_stable_path=MagicMock(return_value=None),
        current_timezone=MagicMock(return_value="Europe/Madrid"),
        current_keymap=MagicMock(return_value=None),
        is_archiso=MagicMock(return_value=False),
        hash_password=MagicMock(side_effect=lambda password: f"$6$fake${password}"),
        live_system=live_system,
    )
    for name in ("list_disks", "disk_stable_path", "current_timezone", "current_keymap", "is_archiso", "hash_password"):
        monkeypatch.setattr(f"keystone.cli.init.{name}", getattr(env, name))
    monkeypatch.setattr("keystone.cli.init.timezone_exists", live_system.timezone_exists)
    monkeypatch.setattr("keystone.cli.init.keymap_exists", live_system.keymap_exists)
    return env


@pytest.fixture
def init(tmp_path) -> Callable[..., Result]:
    """
    Invoke `keystone init --host laptop <tmp_path>/config` with the given answers.
    """

    def _init(answers: str | None = ANSWERS, *args: str, path: Path | None = None) -> Result:
        target = path or tmp_path / "config"
        return CliRunner().invoke(app, ["init", "--host", "laptop", str(target), *args], input=answers)

    return _init


def _specs(path: Path) -> tuple[InstallSpec, SystemSpec]:
    """
    Load the generated host's specs, schema only.
    """
    return load_host_config(path, "laptop", schema_only=True)


# ----------------------
# Tests - generated repo
# ----------------------


def test_init_creates_repo(init_env, init, real_git, tmp_path):
    """
    Test a run with the defaults: the repo validates, is committed by keystone and holds the answers.
    """
    result = init()

    assert result.exit_code == 0, result.output
    path = tmp_path / "config"
    load_host_config(path, "laptop", schema_only=True)
    assert real_git(path, "log", "--format=%an|%s") == "keystone|Initial commit"
    assert real_git(path, "log", "--format=%b") == f"Generated automatically by `keystone init` v{__version__}."

    install, system = _specs(path)
    assert install.storage.disk == "/dev/vda"
    assert system.network.hostname == "laptop"
    assert (system.system.user.name, system.system.user.password) == ("alice", "$6$fake$s3cret")
    assert (system.system.time_region, system.system.keymap) == ("Europe/Madrid", "us")
    assert system.packages.video_drivers.mode == "auto"
    init_env.hash_password.assert_called_once_with("s3cret")


def test_init_default_path(init_env, real_git, monkeypatch, tmp_path):
    """
    Test that the repo goes to ./keystone-config without a path.
    """
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["init", "--host", "laptop"], input=ANSWERS)

    assert result.exit_code == 0, result.output
    assert (tmp_path / "keystone-config" / "keystone.yml").is_file()


def test_init_without_host(init_env, tmp_path):
    """
    Test that without `--host` the hostname has no default, and the host is named after the hostname answer.
    """
    path = tmp_path / "config"
    # An empty hostname is asked again, as there is no default to fall back to
    result = CliRunner().invoke(app, ["init", str(path)], input="alice\ns3cret\ns3cret\n\nworkstation\n1\n\n\n")

    assert result.exit_code == 0, result.output
    _, system = load_host_config(path, "workstation", schema_only=True)
    assert system.network.hostname == "workstation"
    assert "keystone install --host workstation" in result.output


def test_init_answers(init_env, init, tmp_path):
    """
    Test that every answer given overrides its default, and the chosen disk is the one numbered.
    """
    init_env.list_disks.return_value = [VDA, NVME]
    init_env.current_keymap.return_value = "es"

    result = init("bob\npw\npw\nworkstation\n2\nAmerica/New_York\nde-latin1\n")

    assert result.exit_code == 0, result.output
    install, system = _specs(tmp_path / "config")
    assert install.storage.disk == "/dev/nvme0n1"
    assert (system.system.user.name, system.network.hostname) == ("bob", "workstation")
    assert (system.system.time_region, system.system.keymap) == ("America/New_York", "de-latin1")


@pytest.mark.parametrize(
    "stable_path, expected",
    [
        ("/dev/disk/by-id/nvme-Samsung_SSD_980_S64DNX0R", "/dev/disk/by-id/nvme-Samsung_SSD_980_S64DNX0R"),
        (None, "/dev/nvme0n1"),
    ],
    ids=["stable-link", "kernel-name"],
)
def test_init_writes_stable_disk_path(init_env, init, tmp_path, stable_path, expected):
    """
    Test that the chosen disk is written by its stable link, or by its kernel name when udev made none.
    """
    init_env.list_disks.return_value = [VDA, NVME]
    init_env.disk_stable_path.return_value = stable_path

    result = init("alice\npw\npw\n\n2\n\n\n")

    assert result.exit_code == 0, result.output
    install, _ = _specs(tmp_path / "config")
    assert install.storage.disk == expected
    init_env.disk_stable_path.assert_called_once_with("/dev/nvme0n1")


def test_init_detected_keymap_is_the_default(init_env, init, tmp_path):
    """
    Test that a keymap detected on this machine is offered as the default.
    """
    init_env.current_keymap.return_value = "es"

    result = init()

    assert "[es]" in result.output
    assert _specs(tmp_path / "config")[1].system.keymap == "es"


def test_init_without_gpu_drivers(init_env, init, tmp_path):
    """
    Test that the drivers are left out when keystone can't pick them for this machine (no GPU detected).
    """
    init_env.live_system.detect_gpus.return_value = []

    init()

    assert _specs(tmp_path / "config")[1].packages.video_drivers.mode == "none"


# ----------------------
# Tests - questions
# ----------------------


def test_init_asks_again(init_env, init, tmp_path):
    """
    Test that an invalid answer is asked again, with the reason.
    """
    init_env.live_system.timezone_exists.side_effect = lambda zone: zone != "Mars/Base"
    init_env.live_system.keymap_exists.side_effect = lambda keymap: keymap != "klingon"

    result = init("Bad\nalice\npw\npw\nbad.name\n\n7\n1\nMars/Base\n\nklingon\n\n")

    assert result.exit_code == 0, result.output
    # Quoted, as only the reasons quote them: the answers themselves are echoed bare
    for rejected in ("'Bad'", "'bad.name'", "'Mars/Base'", "'klingon'"):
        assert rejected in result.output
    assert _specs(tmp_path / "config")[1].system.user.name == "alice"


def test_init_password_confirmation(init_env, init):
    """
    Test that a password is asked again until both entries match, and never echoed.
    """
    result = init("alice\none\ntwo\ns3cret\ns3cret\n\n1\n\n\n")

    assert result.exit_code == 0, result.output
    assert "s3cret" not in result.output
    init_env.hash_password.assert_called_once_with("s3cret")


def test_init_always_confirms_the_disk(init_env, init):
    """
    Test that the disk is asked for even when it is the only one: it gets erased on install.
    """
    result = init()

    assert "/dev/vda" in result.output
    assert "ALL ITS DATA IS ERASED" in result.output


def test_init_disk_table(init_env, init):
    """
    Test that each disk is shown with its number, size and model.
    """
    init_env.list_disks.return_value = [VDA, NVME]

    result = init("alice\npw\npw\n\n1\n\n\n")

    assert "/dev/nvme0n1" in result.output
    assert "512.0 GiB" in result.output
    assert "Samsung SSD 980" in result.output


# ----------------------
# Tests - refusals and failures
# ----------------------


def test_init_refuses_content(init_env, init, tmp_path):
    """
    Test that a path with content stops init before any question, untouched.
    """
    path = tmp_path / "config"
    path.mkdir()
    (path / "notes.txt").write_text("mine")

    result = init(None)

    assert result.exit_code == 61
    assert str(path) in result.output
    assert [p.name for p in path.iterdir()] == ["notes.txt"]


def test_init_refuses_a_file(init_env, init, tmp_path):
    """
    Test that a path that is a file is refused.
    """
    (tmp_path / "config").write_text("mine")

    assert init(None).exit_code == 61


def test_init_refuses_an_unwritable_path(init_env, init, tmp_path):
    """
    Test that a path where nothing can be created stops init before any question: without input, one would abort it.
    """
    (tmp_path / "file").write_text("mine")
    path = tmp_path / "file" / "config"

    result = init(None, path=path)

    assert result.exit_code == 63
    assert str(path) in result.output


def test_init_into_empty_directory(init_env, init, tmp_path):
    """
    Test that an existing empty directory is used.
    """
    (tmp_path / "config").mkdir()

    assert init().exit_code == 0
    assert (tmp_path / "config" / "keystone.yml").is_file()


def test_init_invalid_host(init_env, init):
    """
    Test that a host that can't be a hostname is rejected while parsing the command line.
    """
    result = CliRunner().invoke(app, ["init", "--host", "bad.name"])

    assert result.exit_code == 2
    assert "--host" in result.output
    assert "'bad.name'" in result.output


def test_init_common_host(init_env, init):
    """
    Test that `common`, the directory every host shares, is rejected as a host while parsing the command line.
    """
    result = CliRunner().invoke(app, ["init", "--host", "common"])

    assert result.exit_code == 2
    assert "--host" in result.output
    assert "hosts/common" in result.output


def test_init_common_hostname_without_host(init_env, tmp_path):
    """
    Test that without `--host` the hostname `common` is asked again, as it would name the host too.
    """
    path = tmp_path / "config"
    answers = "alice\ns3cret\ns3cret\ncommon\nworkstation\n1\n\n\n"
    result = CliRunner().invoke(app, ["init", str(path)], input=answers)

    assert result.exit_code == 0, result.output
    assert "hosts/common" in result.output
    assert [host.name for host in (path / "hosts").iterdir()] == ["workstation"]


def test_init_common_hostname_with_host(init_env, init, tmp_path):
    """
    Test that a machine can be called `common` if its host has another name: only the directory is reserved.
    """
    result = init("alice\ns3cret\ns3cret\ncommon\n1\n\n\n")

    assert result.exit_code == 0, result.output
    assert _specs(tmp_path / "config")[1].network.hostname == "common"


def test_init_no_disk(init_env, init, tmp_path):
    """
    Test that a machine without disks stops init, without creating anything.
    """
    init_env.list_disks.return_value = []

    result = init()

    assert result.exit_code == 18
    assert list(tmp_path.iterdir()) == []


def test_init_aborted(init_env, init, tmp_path):
    """
    Test that stopping in the middle of the questions (here, input runs out) creates nothing.
    """
    result = init("alice\n")

    assert result.exit_code == 1
    assert list(tmp_path.iterdir()) == []


# ----------------------
# Tests - messages
# ----------------------


def test_init_next_steps(init_env, init, tmp_path):
    """
    Test that the summary shows how to go on: edit, commit, install.
    """
    result = init()

    assert "hosts/laptop/config.yml" in result.output
    assert "KEYSTONE_LUKS_PASSPHRASE" in result.output
    assert f"keystone install --host laptop {tmp_path / 'config'}" in result.output


def test_init_next_steps_path_is_not_markup(init_env, init, tmp_path):
    """
    Test that a path with brackets is shown as given, not taken for rich markup.
    """
    path = tmp_path / "[b]config"

    result = init(path=path)

    assert result.exit_code == 0, result.output
    assert f"keystone install --host laptop {path}" in result.output


def test_init_on_iso_checks_this_machine(init_env, init, tmp_path):
    """
    Test that on the ISO the repo is checked against this machine, and a mismatch (a disk too small for the
    template) is a warning: the repo is still created, to be edited.
    """
    init_env.is_archiso.return_value = True
    init_env.live_system.disk_usable_space.return_value = 20 * GIB

    result = init()

    assert result.exit_code == 0, result.output
    assert "Warning" in result.output
    assert "20 GiB" in result.output
    assert (tmp_path / "config" / "keystone.yml").is_file()


def test_init_on_iso_valid(init_env, init):
    """
    Test that no warning is shown when the repo fits this machine.
    """
    init_env.is_archiso.return_value = True

    result = init()

    assert result.exit_code == 0, result.output
    assert "Warning" not in result.output


# ----------------------
# Tests - --manifest-only
# ----------------------


def _manifest_only(*args: str) -> Result:
    """
    Invoke `keystone init --manifest-only` without input, so any question would abort it.
    """
    return CliRunner().invoke(app, ["init", "--manifest-only", *args])


def test_manifest_only_makes_a_repo_valid(init_env, init, tmp_path):
    """
    Test the way out of a repo without a manifest: the error of `validate` names the command, and after running it the
    repo is accepted.
    """
    path = tmp_path / "config"
    assert init().exit_code == 0
    (path / "keystone.yml").unlink()
    validate = ["validate", "--schema-only", "--host", "laptop", str(path)]

    refused = CliRunner().invoke(app, validate)
    assert refused.exit_code == 51
    assert "--manifest-only" in refused.output

    result = _manifest_only(str(path))
    assert result.exit_code == 0, result.output

    accepted = CliRunner().invoke(app, validate)
    assert accepted.exit_code == 0, accepted.output


def test_manifest_only_writes_nothing_else(tmp_path):
    """
    Test that the content of the directory is kept, and no git repo is created.
    """
    (tmp_path / "notes.txt").write_text("mine")

    result = _manifest_only(str(tmp_path))

    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keystone.yml", "notes.txt"]
    assert (tmp_path / "notes.txt").read_text() == "mine"


def test_manifest_only_does_not_commit(init_env, init, real_git, tmp_path):
    """
    Test that in a git repo the manifest is left uncommitted and unstaged: the repo is the user's.
    """
    path = tmp_path / "config"
    assert init().exit_code == 0
    real_git(path, "rm", "keystone.yml")
    head = real_git(path, "rev-parse", "HEAD")

    result = _manifest_only(str(path))

    assert result.exit_code == 0, result.output
    assert real_git(path, "rev-parse", "HEAD") == head
    assert real_git(path, "status", "--porcelain") == "D  keystone.yml\n?? keystone.yml"


def test_manifest_only_default_path(monkeypatch, tmp_path):
    """
    Test that without a path the manifest goes to the current directory, not to ./keystone-config.
    """
    monkeypatch.chdir(tmp_path)

    result = _manifest_only()

    assert result.exit_code == 0, result.output
    assert [p.name for p in tmp_path.iterdir()] == ["keystone.yml"]


def test_manifest_only_keeps_an_existing_manifest(tmp_path):
    """
    Test that a repo that already has a manifest is refused, and the manifest left as it is.
    """
    (tmp_path / "keystone.yml").write_text("mine")

    assert _manifest_only(str(tmp_path)).exit_code == 62
    assert (tmp_path / "keystone.yml").read_text() == "mine"


def test_manifest_only_missing_directory(tmp_path):
    """
    Test that a path that doesn't exist is refused, and not created.
    """
    assert _manifest_only(str(tmp_path / "missing")).exit_code == 50
    assert list(tmp_path.iterdir()) == []


def test_manifest_only_refuses_a_file(tmp_path):
    """
    Test that a path that is a file is refused, and left as it is.
    """
    path = tmp_path / "config"
    path.write_text("mine")

    assert _manifest_only(str(path)).exit_code == 50
    assert path.read_text() == "mine"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_manifest_only_without_permission(tmp_path):
    """
    Test that a directory the user can't write to is an error of its own, not a keystone bug.
    """
    tmp_path.chmod(0o555)

    result = _manifest_only(str(tmp_path))

    assert result.exit_code == 63
    assert str(tmp_path) in result.output


def test_manifest_only_with_host(tmp_path):
    """
    Test that `--host` is refused, as no host is created, and nothing is written.
    """
    result = _manifest_only("--host", "laptop", str(tmp_path))

    assert result.exit_code == 22
    assert "--host" in result.output
    assert "--manifest-only" in result.output
    assert list(tmp_path.iterdir()) == []


def test_manifest_only_next_steps(monkeypatch, tmp_path):
    """
    Test that the summary shows how to go on (config of each host, validate, commit), with a path with brackets shown
    as given, not taken for rich markup.
    """
    monkeypatch.chdir(tmp_path)
    Path("[b]config").mkdir()

    result = _manifest_only("[b]config")

    assert result.exit_code == 0, result.output
    assert "keystone.yml created in [b]config" in result.output
    assert "hosts/<host>/config.yml" in result.output
    assert "keystone validate --schema-only --host <host> [b]config" in result.output
    assert "git -C [b]config add keystone.yml hosts" in result.output
    assert "git -C [b]config commit" in result.output
