"""
Suite of tests for the isolation of the integration tests: the copy of the checkout they give to the VMs, and that each
VM is driven by the `sandbox.sh` of that copy, which shares the directory it lives in.
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests.fixtures.sandbox import Sandbox
from tests.integration.conftest import _copy_checkout

# ----------------------
# Helpers
# ----------------------


def _files(root: Path) -> dict[str, str]:
    """
    Return the content of every file under `root`, by its path relative to it.
    """
    return {str(path.relative_to(root)): path.read_text() for path in root.rglob("*") if path.is_file()}


@pytest.fixture
def source(real_git, tmp_path) -> Path:
    """
    A git repo with a commit: two files in one directory, an executable script and a `.gitignore`.
    """
    path = tmp_path / "source"
    (path / "pkg" / "sub").mkdir(parents=True)
    (path / "pkg" / "sub" / "a.py").write_text("a")
    (path / "pkg" / "sub" / "b.py").write_text("b")
    (path / "run.sh").write_text("run")
    (path / "run.sh").chmod(0o755)
    (path / ".gitignore").write_text("ignored/\n")
    real_git(path, "init", "--quiet")
    real_git(path, "add", "--all")
    real_git(path, "commit", "--quiet", "--message", "Initial")
    return path


@pytest.fixture
def committed(source) -> dict[str, str]:
    """
    The files committed in `source`.
    """
    return {"pkg/sub/a.py": "a", "pkg/sub/b.py": "b", "run.sh": "run", ".gitignore": "ignored/\n"}


# ----------------------
# Copy
# ----------------------


def test_copy_checkout_committed(source, committed, tmp_path):
    """
    Test that every committed file is copied, and nothing of `.git`.
    """
    _copy_checkout(source, tmp_path / "copy")

    assert _files(tmp_path / "copy") == committed


def test_copy_checkout_uncommitted(real_git, source, committed, tmp_path):
    """
    Test that the copy has the working tree's content: unstaged, staged and untracked changes, not ignored files.
    """
    (source / "pkg" / "sub" / "a.py").write_text("unstaged")
    (source / "pkg" / "sub" / "b.py").write_text("staged")
    real_git(source, "add", "pkg/sub/b.py")
    (source / "new.py").write_text("untracked")
    (source / "ignored").mkdir()
    (source / "ignored" / "disk.qcow2").write_text("ignored")

    _copy_checkout(source, tmp_path / "copy")

    changes = {"pkg/sub/a.py": "unstaged", "pkg/sub/b.py": "staged", "new.py": "untracked"}
    assert _files(tmp_path / "copy") == committed | changes


def test_copy_checkout_deleted(source, committed, tmp_path):
    """
    Test that a file deleted without staging it, which git still lists, is left out.
    """
    (source / "pkg" / "sub" / "a.py").unlink()

    _copy_checkout(source, tmp_path / "copy")

    del committed["pkg/sub/a.py"]
    assert _files(tmp_path / "copy") == committed


def test_copy_checkout_special_names(source, committed, tmp_path):
    """
    Test that names git would quote in its default output are copied.
    """
    names = ["with space", "ñ.txt", 'quote".txt', "new\nline"]
    for name in names:
        (source / name).write_text(name)

    _copy_checkout(source, tmp_path / "copy")

    assert _files(tmp_path / "copy") == committed | {name: name for name in names}


def test_copy_checkout_executable(source, tmp_path):
    """
    Test that scripts stay executable: the tests run the copy's `sandbox.sh`, and the VM its `bootstrap.sh`.
    """
    _copy_checkout(source, tmp_path / "copy")

    assert os.access(tmp_path / "copy" / "run.sh", os.X_OK)
    assert not os.access(tmp_path / "copy" / "pkg" / "sub" / "a.py", os.X_OK)


def test_copy_checkout_any_directory(source, committed, tmp_path, monkeypatch):
    """
    Test that the copy doesn't depend on the directory pytest is launched from.
    """
    monkeypatch.chdir(source / "pkg")

    _copy_checkout(source, tmp_path / "copy")

    assert _files(tmp_path / "copy") == committed


def test_copy_checkout_not_git(real_git, tmp_path):
    """
    Test that a source git can't list fails, instead of giving the VMs an empty checkout.
    """
    (tmp_path / "plain").mkdir()

    with pytest.raises(subprocess.CalledProcessError):
        _copy_checkout(tmp_path / "plain", tmp_path / "copy")


# ----------------------
# Sandbox
# ----------------------


def test_sandbox_runs_checkout_script(real_git, tmp_path):
    """
    Test that a VM is driven by the `sandbox.sh` of its checkout.
    """
    script = tmp_path / "sandbox.sh"
    script.write_text('#!/bin/sh\necho "$0 $*"\n')
    script.chmod(0o755)
    vm = Sandbox(directory=tmp_path / "vm", ssh_port=2222, checkout=tmp_path)

    result = vm._sandbox_sh("status", timeout=10)

    assert result.stdout == f"{script} status\n"
