"""
Suite of tests for `repo`: where the config repo comes from and which commit is read.

Clones and refs run real git on repos under `tmp_path` (`real_git`, `config_origin`): resolving refs is git's job,
and faking it would only test the fake. Remote URLs are never cloned: those tests fake `subprocess.run`.
"""

import subprocess
from pathlib import Path

import pytest

from keystone import repo
from keystone.contract import load_host_config
from keystone.exceptions import InvalidRepo, InvalidYAMLConfigFile, RefNotFound
from tests.fixtures import VALID_HOST
from tests.unit.conftest import ConfigOrigin

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def fake_git(monkeypatch) -> list[dict]:
    """
    Replace `subprocess.run` with a fake git that fails every command and records it.
    """
    calls: list[dict] = []

    def _run(cmd, **kwargs):
        calls.append({"cmd": cmd, **kwargs})
        return subprocess.CompletedProcess(cmd, 128, "", "fatal: could not read from remote\n")

    monkeypatch.setattr(subprocess, "run", _run)
    return calls


def _marker(path: Path) -> str:
    """
    Return the ref the checkout at `path` was read from, as `config_origin` records it.
    """
    return (path / "marker").read_text()


# ----------------------
# Tests - checkout
# ----------------------


def test_checkout_local_working_tree(fake_git, tmp_path):
    """
    Test that a local repo without a ref is read in place, without running git.
    """
    with repo.checkout(str(tmp_path)) as path:
        assert path == tmp_path
    assert fake_git == []


@pytest.mark.parametrize(
    "ref, marker",
    [
        ("v1", "v1"),  # tag
        ("main", "main"),  # default branch
        ("dev", "dev"),  # another branch, only a remote-tracking branch in the clone
    ],
)
def test_checkout_ref(config_origin: ConfigOrigin, ref, marker):
    """
    Test that a ref is read from a clone at that ref, whatever kind of ref it is.
    """
    with repo.checkout(str(config_origin.path), ref) as path:
        assert path != config_origin.path
        assert _marker(path) == marker


@pytest.mark.parametrize("length", [40, 7])
def test_checkout_commit(config_origin: ConfigOrigin, length):
    """
    Test that a full or abbreviated commit SHA is read from a clone at that commit.
    """
    with repo.checkout(str(config_origin.path), config_origin.v1[:length]) as path:
        assert _marker(path) == "v1"


def test_checkout_tag_wins_over_branch(config_origin: ConfigOrigin, real_git):
    """
    Test that a tag and a branch with the same name resolve to the tag, as git itself does.
    """
    real_git(config_origin.path, "branch", "release", "dev")
    real_git(config_origin.path, "tag", "release", "v1")

    with repo.checkout(str(config_origin.path), "release") as path:
        assert _marker(path) == "v1"


def test_checkout_ignores_working_tree(config_origin: ConfigOrigin):
    """
    Test that a ref is read from its commit: uncommitted changes in the local repo don't leak into the clone.
    """
    (config_origin.path / "marker").write_text("uncommitted")

    with repo.checkout(str(config_origin.path), "main") as path:
        assert _marker(path) == "main"


def test_checkout_removes_clone(config_origin: ConfigOrigin):
    """
    Test that the clone is removed on exit, even when reading it fails.
    """
    with pytest.raises(RuntimeError), repo.checkout(str(config_origin.path), "v1") as path:
        raise RuntimeError("boom")
    assert not path.exists()


def test_checkout_errors_name_source(config_origin: ConfigOrigin):
    """
    Test that a keystone error raised while reading a clone names `<source>@<ref>`, not the temporary path.
    """
    source = str(config_origin.path)

    with pytest.raises(InvalidYAMLConfigFile) as exc_info, repo.checkout(source + "/", "main") as path:
        load_host_config(path, VALID_HOST)

    assert f"File '{source}@main/hosts/{VALID_HOST}/install.yml' is not valid YAML" in exc_info.value.msg
    assert str(path) not in str(exc_info.value)


@pytest.mark.parametrize("ref", ["v9", "-v", "origin/v1"])
def test_checkout_ref_not_found(config_origin: ConfigOrigin, ref):
    """
    Test that a ref that is no branch, tag or commit is reported, and never taken for a git option.
    """
    with pytest.raises(RefNotFound, match=f"Ref '{ref}' not found in "), repo.checkout(str(config_origin.path), ref):
        pass


def test_checkout_clone_fails(real_git, tmp_path):
    """
    Test that a source git can't clone is reported with git's own message.
    """
    with (
        pytest.raises(InvalidRepo, match=r"Can't clone '.*missing': fatal: .*"),
        repo.checkout(str(tmp_path / "missing"), "main"),
    ):
        pass


def test_checkout_remote_default_branch(fake_git):
    """
    Test that a URL without a ref is cloned as it is, at its default branch, and that git never prompts.
    """
    with (
        pytest.raises(InvalidRepo, match="could not read from remote"),
        repo.checkout("https://example.com/config.git"),
    ):
        pass

    assert fake_git[0]["cmd"][:4] == ["git", "clone", "--quiet", "--"]
    assert fake_git[0]["cmd"][4] == "https://example.com/config.git"
    assert fake_git[0]["env"]["GIT_TERMINAL_PROMPT"] == "0"


@pytest.mark.parametrize(
    "source, remote",
    [
        ("https://example.com/config.git", True),
        ("ssh://git@example.com/config.git", True),
        ("git@github.com:me/config.git", True),
        ("deploy.bot@git.example.com:config", True),
        ("/home/me/keystone-config", False),
        ("keystone-config", False),
        ("./me@home/config", False),
    ],
)
def test_is_remote(source, remote):
    """
    Test that URLs, including git's scp-like SSH syntax, are remote and paths are local.
    """
    assert repo.is_remote(source) is remote


@pytest.mark.parametrize(
    "url, match",
    [
        ("http://example.com/config.git", "http:// URLs are not supported"),
        ("ssh://git@example.com/config.git", "ssh:// URLs are not supported"),
        ("file:///srv/config.git", "file:// URLs are not supported"),
        ("git@github.com:me/config.git", "SSH URLs are not supported"),
        ("https://user:token@example.com/config.git", "must not contain credentials"),
        ("https://token@example.com/config.git", "must not contain credentials"),
    ],
)
def test_checkout_rejected_urls(fake_git, url, match):
    """
    Test that only https:// URLs without credentials are accepted, before running git.
    """
    with pytest.raises(InvalidRepo, match=match), repo.checkout(url):
        pass
    assert fake_git == []


@pytest.mark.parametrize(
    "url", ["https://user:s3cret@example.com/config.git", "http://user:s3cret@example.com/config.git"]
)
def test_checkout_credentials_not_echoed(fake_git, url):
    """
    Test that the error for a URL with credentials never repeats them, whatever its scheme.
    """
    with pytest.raises(InvalidRepo) as exc_info, repo.checkout(url):
        pass
    assert "s3cret" not in exc_info.value.msg


@pytest.fixture
def scripted_git(monkeypatch) -> dict[str, subprocess.CompletedProcess]:
    """
    Replace `subprocess.run` with a fake git that answers by subcommand. Unscripted subcommands succeed silently.
    """
    script: dict[str, subprocess.CompletedProcess] = {}

    def _run(cmd, **kwargs):
        subcommand = cmd[3] if cmd[1] == "-C" else cmd[1]
        return script.get(subcommand, subprocess.CompletedProcess(cmd, 0, "", ""))

    monkeypatch.setattr(subprocess, "run", _run)
    return script


def test_checkout_remote_clone(scripted_git):
    """
    Test that a URL without a ref yields its fresh clone, at the default branch: nothing is checked out.
    """
    scripted_git["checkout"] = subprocess.CompletedProcess([], 1, "", "checkout must not run\n")

    with repo.checkout("https://example.com/config.git") as path:
        assert path.name == "repo"


def test_checkout_detach_fails(scripted_git):
    """
    Test that a failure to check out a resolved ref is reported with git's own message.
    """
    scripted_git["rev-parse"] = subprocess.CompletedProcess([], 0, "abc123\n", "")
    scripted_git["checkout"] = subprocess.CompletedProcess([], 1, "", "error: unable to write file\n")

    with (
        pytest.raises(InvalidRepo, match=r"Can't check out 'v1' of 'https://example.com/c.git': error: unable to"),
        repo.checkout("https://example.com/c.git", "v1"),
    ):
        pass


def test_git_missing(monkeypatch):
    """
    Test that a missing git binary is reported as such.
    """

    def _run(cmd, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", _run)

    with pytest.raises(InvalidRepo, match="git is not installed"), repo.checkout("https://example.com/c.git"):
        pass


# ----------------------
# Tests - uncommitted_paths
# ----------------------


def test_uncommitted_paths_clean(config_origin: ConfigOrigin):
    """
    Test that a clean working tree has no uncommitted paths.
    """
    assert repo.uncommitted_paths(config_origin.path, ["keystone.yml", "hosts"]) == []


def test_uncommitted_paths(config_origin: ConfigOrigin, real_git):
    """
    Test that modified, staged, untracked and ignored files under the pathspecs are reported, and nothing else.
    """
    origin = config_origin.path
    host_dir = origin / "hosts" / "test"
    (origin / ".gitignore").write_text("*.secret\n")
    (origin / "README").write_text("outside the pathspecs\n")
    (host_dir / "system.yml").write_text("# modified\n")
    (host_dir / "notes.txt").write_text("untracked\n")
    (host_dir / "pass.secret").write_text("ignored\n")
    (origin / "keystone.yml").write_text("# staged\n")
    real_git(origin, "add", "keystone.yml")

    assert sorted(repo.uncommitted_paths(origin, ["keystone.yml", "hosts"])) == [
        "hosts/test/notes.txt",
        "hosts/test/pass.secret",
        "hosts/test/system.yml",
        "keystone.yml",
    ]


def test_uncommitted_paths_not_a_repo_root(config_origin: ConfigOrigin, fake_git):
    """
    Test that a directory without `.git` is rejected without running git, even inside a working tree.
    """
    with pytest.raises(InvalidRepo, match="is not the root of a git repository"):
        repo.uncommitted_paths(config_origin.path / "hosts", ["test"])
    assert fake_git == []


def test_uncommitted_paths_git_fails(fake_git, tmp_path):
    """
    Test that a failing git status is reported with git's own message, e.g. a repo owned by another user.
    """
    (tmp_path / ".git").mkdir()

    with pytest.raises(InvalidRepo, match=r"git can't read '.*': fatal: could not read from remote$"):
        repo.uncommitted_paths(tmp_path, ["hosts"])


# ----------------------
# Tests - head_ref
# ----------------------


def test_head_ref_branch(config_origin: ConfigOrigin, real_git):
    """
    Test that a working tree on a branch reports the branch, short.
    """
    assert repo.head_ref(config_origin.path) == "main"
    real_git(config_origin.path, "switch", "--quiet", "dev")
    assert repo.head_ref(config_origin.path) == "dev"


def test_head_ref_detached(config_origin: ConfigOrigin, real_git):
    """
    Test that a detached HEAD reports the full commit, even when checked out from a tag.
    """
    real_git(config_origin.path, "switch", "--quiet", "--detach", "v1")
    assert repo.head_ref(config_origin.path) == config_origin.v1


def test_head_ref_of_checkout_at_ref(config_origin: ConfigOrigin, real_git):
    """
    Test that a checkout at a ref is detached, so it reports the full commit even when the ref is a branch.
    """
    main = real_git(config_origin.path, "rev-parse", "main")

    with repo.checkout(str(config_origin.path), "main") as path:
        assert repo.head_ref(path) == main


def test_head_ref_not_a_repo(real_git, monkeypatch, tmp_path):
    """
    Test that a directory outside any git repository is reported with git's own message.
    """
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))

    with pytest.raises(InvalidRepo, match=r"git can't read the HEAD of '.*': fatal: not a git repository"):
        repo.head_ref(tmp_path)


# ----------------------
# Tests - init_repo
# ----------------------


def test_init_repo(real_git, monkeypatch, tmp_path):
    """
    Test that every file lands in a single commit on `main`, authored and committed by keystone, even with a git
    config that signs commits, runs a failing hook and refuses to guess an identity.
    """
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 1\n")
    (hooks / "pre-commit").chmod(0o755)
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(f"[commit]\n\tgpgsign = true\n[core]\n\thooksPath = {hooks}\n[user]\n\tuseConfigOnly = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.delenv(f"GIT_{role}_NAME")
        monkeypatch.delenv(f"GIT_{role}_EMAIL")

    path = tmp_path / "config"
    (path / "hosts").mkdir(parents=True)
    (path / "keystone.yml").write_text("schema_version: 1\n")
    (path / "hosts" / "host.yml").write_text("{}\n")

    repo.init_repo(path, "Initial commit\n\nGenerated by keystone.")

    assert real_git(path, "branch", "--show-current") == "main"
    keystone = "keystone <noreply@keystone.tld>"
    assert real_git(path, "log", "--format=%an <%ae>|%cn <%ce>|%B") == (
        f"{keystone}|{keystone}|Initial commit\n\nGenerated by keystone."
    )
    assert real_git(path, "ls-files").splitlines() == ["hosts/host.yml", "keystone.yml"]
    assert real_git(path, "status", "--porcelain") == ""


def test_init_repo_git_fails(real_git, tmp_path):
    """
    Test that a failing git step is reported with git's own message.
    """
    with pytest.raises(InvalidRepo, match=r"git can't create a repo in '.*': fatal: cannot change to"):
        repo.init_repo(tmp_path / "missing", "Initial commit")
