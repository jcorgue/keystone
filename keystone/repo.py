"""
Access to the config repo: where it comes from and which commit is read.

A repo is a local path or an `https://` URL, optionally at a ref: a branch, a tag or a commit. Every git call
keystone makes lives here.
"""

import os
import re
import subprocess
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from keystone.exceptions import (
    GitFailed,
    GitMissing,
    KeystoneException,
    RefNotFound,
    RepoNotGitRoot,
    RepoURLWithCredentials,
    SSHRepoURL,
    UnsupportedURLScheme,
)

_KEYSTONE_IDENTITY = {
    f"GIT_{role}_{field}": value
    for role in ("AUTHOR", "COMMITTER")
    for field, value in (("NAME", "keystone"), ("EMAIL", "noreply@keystone.tld"))
}
"""Who commits what keystone generates, whatever git identity the machine has (the live ISO has none)."""

_SCP_LIKE_URL = re.compile(r"^[\w.-]+@[\w.-]+:")
"""git's scp-like syntax for SSH (`git@github.com:me/config.git`), which has no `://`."""


def _git(*args: str, action: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """
    Run git, capturing its output, without ever prompting: a repo that needs credentials fails instead of waiting.

    Args:
        *args: git's arguments.
        action: What keystone is doing, for the errors: completes "git can't ...", e.g. `clone 'https://…'`.
        env: Extra environment variables for git.

    Raises:
        GitMissing: If git is not installed.
    """
    command = ["git", *args]
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
        )
    except FileNotFoundError as e:
        raise GitMissing(command, action) from e


def _failed(result: subprocess.CompletedProcess[str], action: str) -> GitFailed:
    """
    Build the error for a git command that exited non-zero.
    """
    return GitFailed(list(result.args), result.returncode, result.stderr, action)


def is_remote(source: str) -> bool:
    """
    Tell whether `source` is a URL rather than a local path, including git's scp-like SSH syntax.
    """
    return "://" in source or _SCP_LIKE_URL.match(source) is not None


def _check_url(url: str) -> None:
    """
    Accept only `https://` URLs without credentials.

    SSH would need keys on the live ISO. Credentials in the URL would end up on git's command line and in logs, so
    the error never repeats such a URL.

    Raises:
        UnsupportedRepoURL: If the URL has credentials or isn't `https://`.
    """
    if _SCP_LIKE_URL.match(url):
        raise SSHRepoURL()
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise UnsupportedURLScheme(parts.scheme)
    if parts.username is not None:
        raise RepoURLWithCredentials()


def _resolve_ref(clone: Path, ref: str, source: str) -> str:
    """
    Return the commit `ref` points to in a fresh clone.

    `<ref>` resolves tags, commits (full or abbreviated) and the default branch; `origin/<ref>` resolves the other
    branches, which a clone only has as remote-tracking branches. A tag wins over a branch with the same name.

    Raises:
        RefNotFound: If `ref` is no branch, tag or commit of the repo.
    """
    for candidate in (ref, f"origin/{ref}"):
        result = _git(
            "-C",
            str(clone),
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            f"{candidate}^{{commit}}",
            action=f"resolve '{ref}' in '{source}'",
        )
        if result.returncode == 0:
            return result.stdout.strip()
    raise RefNotFound(ref, source)


@contextmanager
def checkout(source: str, ref: str | None = None) -> Generator[Path]:
    """
    Yield the directory to read the config repo from.

    A local repo without `ref` is read as it is, working tree included. Anything else is cloned into a temporary
    directory, removed on exit: a URL at its default branch or at `ref`, a local repo at `ref`.

    The temporary path means nothing to the user, so keystone errors raised while reading a clone name
    `<source>@<ref>` instead (e.g. `https://github.com/me/config@v1.0.1/hosts/laptop/config.yml`).

    Args:
        source: Local path or `https://` URL of the repo.
        ref: Branch, tag or commit to read, or None.

    Yields:
        The root of the repo to read.

    Raises:
        UnsupportedRepoURL: If the URL is not supported.
        GitFailed: If the clone or the checkout fails, or git is not installed.
        RefNotFound: If `ref` is not in the repo.
    """
    remote = is_remote(source)
    if not remote and ref is None:
        yield Path(source)
        return

    if remote:
        _check_url(source)

    with tempfile.TemporaryDirectory(prefix="keystone-repo-") as tmp:
        # Resolved, as the loader names the files: a symlink in the temporary path would keep it in the errors
        clone = Path(tmp).resolve() / "repo"
        action = f"clone '{source}'"
        result = _git("clone", "--quiet", "--", source, str(clone), action=action)
        if result.returncode != 0:
            raise _failed(result, action)

        if ref is not None:
            commit = _resolve_ref(clone, ref, source)
            action = f"check out '{ref}' of '{source}'"
            result = _git("-C", str(clone), "checkout", "--quiet", "--detach", commit, action=action)
            if result.returncode != 0:
                raise _failed(result, action)

        try:
            yield clone
        except KeystoneException as e:
            label = f"{source.rstrip('/')}@{ref}" if ref else source.rstrip("/")
            e.msg = e.msg.replace(str(clone), label)
            e.args = (e.msg,)
            raise


def head_ref(repo: Path) -> str:
    """
    Return what HEAD of the git working tree at `repo` points to: its branch, or the full commit when detached.

    Detached means a tag or a commit was checked out: there is no branch, so the commit is the exact point read.

    Raises:
        GitFailed: If git can't read HEAD, e.g. `repo` is not a git repository, or git is not installed.
    """
    branch = _git("-C", str(repo), "symbolic-ref", "--quiet", "--short", "HEAD", action=_read_head(repo))
    if branch.returncode == 0:
        return branch.stdout.strip()
    return head_commit(repo)


def head_commit(repo: Path) -> str:
    """
    Return the full commit HEAD of the git working tree at `repo` points to, whether on a branch or detached: the
    exact config a run applied, which a branch name isn't once the branch moves.

    Raises:
        GitFailed: If git can't read HEAD, e.g. `repo` is not a git repository, or git is not installed.
    """
    action = _read_head(repo)
    commit = _git("-C", str(repo), "rev-parse", "--verify", "HEAD^{commit}", action=action)
    if commit.returncode == 0:
        return commit.stdout.strip()
    raise _failed(commit, action)


def _read_head(repo: Path) -> str:
    """
    Return what reading HEAD of `repo` is called in a `GitFailed`, the same for the branch and the commit.
    """
    return f"read the HEAD of '{repo}'"


def init_repo(path: Path, message: str) -> None:
    """
    Make the directory at `path` a git repo whose only commit, on `main`, holds every file in it.

    keystone authors and commits it, so the user's identity, signing and hooks never get involved: generating a
    repo needs no git config and never asks for a key's PIN.

    Args:
        path (Path): Directory with the files to commit.
        message (str): Commit message, subject and body.

    Raises:
        GitFailed: If a git step fails, or git is not installed.
    """
    action = f"create a repo in '{path}'"
    for args in (
        ("init", "--quiet", "--initial-branch=main"),
        ("add", "--all"),
        ("-c", "commit.gpgsign=false", "commit", "--quiet", "--no-verify", "--message", message),
    ):
        result = _git("-C", str(path), *args, action=action, env=_KEYSTONE_IDENTITY)
        if result.returncode != 0:
            raise _failed(result, action)


def uncommitted_paths(repo: Path, pathspecs: list[str]) -> list[str]:
    """
    Return the files under `pathspecs` that differ from the last commit of the git repository at `repo`.

    Counts modified, staged, deleted, untracked and ignored files: anything that would be read from the working
    tree but is not in the commit. A repository without commits reports every file.

    Args:
        repo: Root of the git working tree.
        pathspecs: Paths to check, relative to `repo`.

    Returns:
        The paths as `git status --porcelain` prints them, relative to `repo`. Empty if everything is committed.

    Raises:
        RepoNotGitRoot: If `repo` is not the root of a git repository.
        GitFailed: If git fails (e.g. a repository owned by another user, see `safe.directory`) or is not installed.
    """
    # A `.git` directory (or file, in worktrees and submodules) only exists at the root of a working tree
    if not (repo / ".git").exists():
        raise RepoNotGitRoot(repo)

    action = f"read '{repo}'"
    result = _git(
        "-C", str(repo), "status", "--porcelain", "--ignored", "--untracked-files=all", "--", *pathspecs, action=action
    )
    if result.returncode != 0:
        raise _failed(result, action)

    # Porcelain v1 lines are "XY <path>": a two-letter status, a space and the path
    return [line[3:] for line in result.stdout.splitlines()]
