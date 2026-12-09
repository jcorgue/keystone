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

from keystone.exceptions import InvalidRepo, KeystoneException, RefNotFound

_KEYSTONE_IDENTITY = {
    f"GIT_{role}_{field}": value
    for role in ("AUTHOR", "COMMITTER")
    for field, value in (("NAME", "keystone"), ("EMAIL", "noreply@keystone.tld"))
}
"""Who commits what keystone generates, whatever git identity the machine has (the live ISO has none)."""

_SCP_LIKE_URL = re.compile(r"^[\w.-]+@[\w.-]+:")
"""git's scp-like syntax for SSH (`git@github.com:me/config.git`), which has no `://`."""


def _git(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """
    Run git, capturing its output, without ever prompting: a repo that needs credentials fails instead of waiting.

    Args:
        *args: git's arguments.
        env: Extra environment variables for git.

    Raises:
        InvalidRepo: If git is not installed.
    """
    try:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
        )
    except FileNotFoundError as e:
        raise InvalidRepo("git is not installed") from e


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
        InvalidRepo: If the URL has credentials or isn't `https://`.
    """
    if _SCP_LIKE_URL.match(url):
        raise InvalidRepo("SSH URLs are not supported: remote repos must be https:// URLs")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise InvalidRepo(f"{parts.scheme}:// URLs are not supported: remote repos must be https:// URLs")
    if parts.username is not None:
        raise InvalidRepo("The repo URL must not contain credentials: private repos are not supported yet")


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
            "-C", str(clone), "rev-parse", "--verify", "--quiet", "--end-of-options", f"{candidate}^{{commit}}"
        )
        if result.returncode == 0:
            return result.stdout.strip()
    raise RefNotFound(f"Ref '{ref}' not found in '{source}': use a branch, a tag or a commit")


@contextmanager
def checkout(source: str, ref: str | None = None) -> Generator[Path]:
    """
    Yield the directory to read the config repo from.

    A local repo without `ref` is read as it is, working tree included. Anything else is cloned into a temporary
    directory, removed on exit: a URL at its default branch or at `ref`, a local repo at `ref`.

    The temporary path means nothing to the user, so keystone errors raised while reading a clone name
    `<source>@<ref>` instead (e.g. `https://github.com/me/config@v1.0.1/hosts/laptop/install.yml`).

    Args:
        source: Local path or `https://` URL of the repo.
        ref: Branch, tag or commit to read, or None.

    Yields:
        The root of the repo to read.

    Raises:
        InvalidRepo: If the URL is not supported, the clone fails or git is not installed.
        RefNotFound: If `ref` is not in the repo.
    """
    remote = is_remote(source)
    if not remote and ref is None:
        yield Path(source)
        return

    if remote:
        _check_url(source)

    with tempfile.TemporaryDirectory(prefix="keystone-repo-") as tmp:
        clone = Path(tmp) / "repo"
        result = _git("clone", "--quiet", "--", source, str(clone))
        if result.returncode != 0:
            raise InvalidRepo(f"Can't clone '{source}': {result.stderr.strip()}")

        if ref is not None:
            commit = _resolve_ref(clone, ref, source)
            result = _git("-C", str(clone), "checkout", "--quiet", "--detach", commit)
            if result.returncode != 0:
                raise InvalidRepo(f"Can't check out '{ref}' of '{source}': {result.stderr.strip()}")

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
        InvalidRepo: If git can't read HEAD, e.g. `repo` is not a git repository.
    """
    branch = _git("-C", str(repo), "symbolic-ref", "--quiet", "--short", "HEAD")
    if branch.returncode == 0:
        return branch.stdout.strip()

    commit = _git("-C", str(repo), "rev-parse", "--verify", "HEAD^{commit}")
    if commit.returncode == 0:
        return commit.stdout.strip()
    raise InvalidRepo(f"git can't read the HEAD of '{repo}': {commit.stderr.strip()}")


def init_repo(path: Path, message: str) -> None:
    """
    Make the directory at `path` a git repo whose only commit, on `main`, holds every file in it.

    keystone authors and commits it, so the user's identity, signing and hooks never get involved: generating a
    repo needs no git config and never asks for a key's PIN.

    Args:
        path (Path): Directory with the files to commit.
        message (str): Commit message, subject and body.

    Raises:
        InvalidRepo: If a git step fails.
    """
    for args in (
        ("init", "--quiet", "--initial-branch=main"),
        ("add", "--all"),
        ("-c", "commit.gpgsign=false", "commit", "--quiet", "--no-verify", "--message", message),
    ):
        result = _git("-C", str(path), *args, env=_KEYSTONE_IDENTITY)
        if result.returncode != 0:
            raise InvalidRepo(f"git can't create a repo in '{path}': {result.stderr.strip()}")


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
        InvalidRepo: If `repo` is not the root of a git repository, git is not installed, or git fails (e.g. a
            repository owned by another user, see `safe.directory`).
    """
    # A `.git` directory (or file, in worktrees and submodules) only exists at the root of a working tree
    if not (repo / ".git").exists():
        raise InvalidRepo(f"'{repo}' is not the root of a git repository, and only committed config is installed")

    result = _git("-C", str(repo), "status", "--porcelain", "--ignored", "--untracked-files=all", "--", *pathspecs)
    if result.returncode != 0:
        raise InvalidRepo(f"git can't read '{repo}': {result.stderr.strip()}")

    # Porcelain v1 lines are "XY <path>": a two-letter status, a space and the path
    return [line[3:] for line in result.stdout.splitlines()]
