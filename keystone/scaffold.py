"""
Generate a config repo from the templates in `keystone/templates/`: what `keystone init` writes.

The templates are the only source of the documented repo format. Whatever is rendered is loaded back with the same
models as `keystone validate` before it is committed, so a template can't drift from the contract.
"""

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
from keystone.contract import (
    CONFIG_SCHEMA_VERSION,
    HOSTS_DIR,
    INSTALL_FILE,
    MANIFEST_FILE,
    SYSTEM_FILE,
    DriversModeEnum,
    load_host_config,
)
from keystone.repo import init_repo

_COMMIT_MESSAGE = f"Initial commit\n\nGenerated automatically by `keystone init` v{__version__}."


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


def keystone_range(version: str = __version__) -> str:
    """
    Return the keystone versions a new repo accepts: from this release to the next one that may break it.

    Before 1.0 a minor release may change behaviour, so the range stops at the next minor; after 1.0, at the next
    major (`docs/development/architecture.md` § Versioning).

    Args:
        version (str): The running keystone version.

    Returns:
        str: A PEP 440 specifier, e.g. ">=0.3,<0.4" or ">=1.2,<2".
    """
    v = Version(version)
    upper = f"{v.major}.{v.minor + 1}" if v.major == 0 else f"{v.major + 1}"
    return f">={v.major}.{v.minor},<{upper}"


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


def render_repo(answers: RepoAnswers) -> dict[Path, str]:
    """
    Render the files of a config repo with one host.

    Args:
        answers (RepoAnswers): The values to fill in.

    Returns:
        dict[Path, str]: Each file's path, relative to the repo root, and its contents.
    """
    # Every answer is text; str() also turns the enums into their value, which safe_dump can't represent
    values = {key: _yaml_scalar(str(value)) for key, value in asdict(answers).items()}
    values |= {"schema_version": _yaml_scalar(CONFIG_SCHEMA_VERSION), "keystone_range": _yaml_scalar(keystone_range())}

    host_dir = Path(HOSTS_DIR, answers.host)
    targets = {
        MANIFEST_FILE: Path(MANIFEST_FILE),
        INSTALL_FILE: host_dir / INSTALL_FILE,
        SYSTEM_FILE: host_dir / SYSTEM_FILE,
    }
    templates = files("keystone.templates")
    return {path: Template(templates.joinpath(name).read_text()).substitute(values) for name, path in targets.items()}


def create_repo(path: Path, answers: RepoAnswers) -> None:
    """
    Create a config repo at `path`: render it, check it against the contract and commit it.

    Everything happens in a temporary directory next to `path` and is moved there only once complete, so a failure
    (or Ctrl+C) never leaves a half-written repo behind.

    Args:
        path (Path): Where to create the repo. It must not exist, or be an empty directory.
        answers (RepoAnswers): The values to fill in.

    Raises:
        InvalidConfig: If the rendered repo doesn't validate (schema only): a template out of sync with the contract.
        GitFailed: If git can't create the repo.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # Same filesystem as `path`, so the final rename is atomic. Removed on exit, with whatever is left inside
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".keystone-init-") as tmp:
        staging = Path(tmp, "repo")
        for relative, content in render_repo(answers).items():
            (staging / relative).parent.mkdir(parents=True, exist_ok=True)
            (staging / relative).write_text(content)
        load_host_config(staging, answers.host, schema_only=True)
        init_repo(staging, _COMMIT_MESSAGE)
        staging.rename(path)  # Replaces `path` only if it is an empty directory
