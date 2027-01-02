"""
Generate a config repo, or only its manifest, from the templates in `keystone/templates/`: what `keystone init` writes.

The templates are the only source of the documented repo format. A new repo is loaded back with the same models as
`keystone validate` before it is committed, so a template can't drift from the contract.
"""

import contextlib
import tempfile
from dataclasses import asdict, dataclass
from importlib.resources import files
from pathlib import Path
from string import Template
from typing import cast

import yaml
from packaging.version import Version
from passlib.handlers.sha2_crypt import sha512_crypt

from keystone.__version__ import __version__
from keystone.contract import CONFIG_SCHEMA_VERSION, DriversModeEnum
from keystone.exceptions import ManifestAlreadyExists, RepoNotWritten, RepoPathNotEmpty
from keystone.loader import CONFIG_FILE, HOSTS_DIR, MANIFEST_FILE, load_host_config
from keystone.repo import init_repo

_COMMIT_MESSAGE = f"Initial commit\n\nGenerated automatically by `keystone init` v{__version__}."
_TEMPLATES = files("keystone.templates")
_STAGING_PREFIX = ".keystone-init-"


@dataclass(frozen=True)
class RepoAnswers:
    """Everything a generated repo depends on: the answers to `keystone init` and what it detected."""

    host: str
    disk: str
    hostname: str
    user: str
    password_hash: str
    time_region: str
    keymap: str
    video_mode: DriversModeEnum


def minimum_keystone(version: str = __version__) -> str:
    """
    Return the keystone versions a new repo accepts: this release or a newer one, as keystone keeps reading the configs
    that work today (ADR-0016).

    Args:
        version (str): The running keystone version.

    Returns:
        str: A PEP 440 specifier, e.g. ">=0.3" for any 0.3 release.
    """
    v = Version(version)
    return f">={v.major}.{v.minor}"


def hash_password(password: str) -> str:
    """
    Hash a password as SHA-512 crypt (`$6$...`), the format `UserConfig.password` takes, with a random salt.

    Args:
        password (str): The plaintext password. It is never stored, logged or passed to another process.

    Returns:
        str: The hash, e.g. "$6$rounds=656000$<salt>$<hash>".
    """
    # passlib is untyped; `hash()` returns the hash as a str
    return cast(str, sha512_crypt.hash(password))


def _yaml_scalar(value: str | int) -> str:
    """
    Serialize a value as a YAML scalar, quoted only when it would load as something else (e.g. `yes`, `>=0.1`).
    """
    return yaml.safe_dump(value, width=float("inf")).removesuffix("\n...\n").rstrip("\n")


def _render_manifest() -> str:
    """
    Render the manifest of a config repo: the current schema, and this keystone as the minimum. It depends on nothing
    else, so every repo created by the same version has the same one.
    """
    values = {
        "schema_version": _yaml_scalar(CONFIG_SCHEMA_VERSION),
        "minimum_keystone": _yaml_scalar(minimum_keystone()),
    }
    return Template(_TEMPLATES.joinpath(MANIFEST_FILE).read_text()).substitute(values)


def write_manifest(path: Path) -> None:
    """
    Write the manifest, and nothing else, in a directory that may hold anything: it turns an existing repo into a config
    repo. Committing it is up to the user.

    Args:
        path (Path): Root of the repo. It must be an existing directory.

    Raises:
        ManifestAlreadyExists: If there is already a manifest, which is left as it is.
        RepoNotWritten: If the system refuses the write. No half-written manifest is left behind.
    """
    content = _render_manifest()
    manifest_file = path / MANIFEST_FILE

    try:
        with manifest_file.open("x") as f:
            f.write(content)

    except FileExistsError as e:
        raise ManifestAlreadyExists(manifest_file) from e

    except OSError as e:
        # If the file is there, this call created it: an existing one raises FileExistsError. Left half-written (e.g. a
        # full disk), it would make the next try fail with ManifestAlreadyExists
        with contextlib.suppress(OSError):
            manifest_file.unlink()
        raise RepoNotWritten(manifest_file, e.strerror or str(e)) from e


def _render_repo(answers: RepoAnswers) -> dict[Path, str]:
    """
    Render the files of a config repo with one host.

    Args:
        answers (RepoAnswers): The values to fill in.

    Returns:
        dict[Path, str]: Each file's path, relative to the repo root, and its contents.
    """
    # Every answer is text; str() also turns the enums into their value, which safe_dump can't represent
    values = {key: _yaml_scalar(str(value)) for key, value in asdict(answers).items()}
    config_content = Template(_TEMPLATES.joinpath(CONFIG_FILE).read_text()).substitute(values)
    content = {
        Path(MANIFEST_FILE): _render_manifest(),
        Path(HOSTS_DIR, answers.host, CONFIG_FILE): config_content,
    }
    return content


def check_target(path: Path) -> None:
    """
    Refuse a path where a config repo can't be created, before asking the user anything.

    Args:
        path (Path): Where the repo would go. Its parents may not exist yet.

    Raises:
        RepoPathNotEmpty: If `path` is a file or a directory with content: keystone never overwrites anything.
        RepoNotWritten: If the system doesn't let the user create anything there.
    """
    try:
        target = path.resolve()
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise RepoPathNotEmpty(path)

        # Missing parents are created later, so what counts is the closest directory that exists. Creating something in
        # it is the only check that says why it can't be done: `os.access` only answers yes or no
        closest = next(p for p in (target, *target.parents) if p.exists())
        with tempfile.TemporaryDirectory(dir=closest, prefix=_STAGING_PREFIX):
            pass

    except OSError as e:
        raise RepoNotWritten(path, e.strerror or str(e)) from e


def create_repo(path: Path, answers: RepoAnswers) -> None:
    """
    Create a config repo at `path`: render it, check it against the contract and commit it.

    Everything happens in a temporary directory and is moved to `path` only once complete, so a failure (or Ctrl+C)
    before that leaves no repo behind.

    Args:
        path (Path): Where to create the repo. It must not exist, or be an empty directory.
        answers (RepoAnswers): The values to fill in.

    Raises:
        RepoPathNotEmpty, RepoNotWritten: See `check_target`. The latter also if a later write fails.
        InvalidConfig: If the rendered repo doesn't validate (schema only): a template out of sync with the contract.
        GitFailed: If git can't create the repo.
    """
    check_target(path)

    # Resolved because `.parent` only reads the text of the path: the parent of `.` is `.`
    target = path.resolve()
    exists = target.exists()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # On the same filesystem as the target, so nothing is copied when moving. Inside it if it exists: it may be a
        # mount point, or its parent not writable. Removed on exit, with whatever is left inside
        staging_parent = target if exists else target.parent
        with tempfile.TemporaryDirectory(dir=staging_parent, prefix=_STAGING_PREFIX) as tmp:
            staging = Path(tmp, "repo")
            for relative, content in _render_repo(answers).items():
                (staging / relative).parent.mkdir(parents=True, exist_ok=True)
                (staging / relative).write_text(content)
            load_host_config(staging, answers.host, schema_only=True)
            init_repo(staging, _COMMIT_MESSAGE)

            if exists:
                # Filled, not replaced: the user's shell may be in it (`keystone init .`), and would be left in a
                # deleted directory
                for entry in list(staging.iterdir()):
                    entry.rename(target / entry.name)
            else:
                staging.rename(target)

    except OSError as e:
        raise RepoNotWritten(path, e.strerror or str(e)) from e
