"""
Generate a config repo, or only its manifest, from the templates in `keystone/templates/`: what `keystone init` writes.

The templates are the only source of the documented repo format. A new repo is loaded back with the same models as
`keystone validate` before it is committed, so a template can't drift from the contract.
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
from keystone.contract import CONFIG_SCHEMA_VERSION, DriversModeEnum
from keystone.exceptions import ManifestAlreadyExists
from keystone.loader import CONFIG_FILE, HOSTS_DIR, MANIFEST_FILE, load_host_config
from keystone.repo import init_repo

_COMMIT_MESSAGE = f"Initial commit\n\nGenerated automatically by `keystone init` v{__version__}."
_TEMPLATES = files("keystone.templates")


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
    """
    content = _render_manifest()
    manifest_file = path / MANIFEST_FILE

    try:
        with manifest_file.open("x") as f:
            f.write(content)

    except FileExistsError as e:
        raise ManifestAlreadyExists(manifest_file) from e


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
        for relative, content in _render_repo(answers).items():
            (staging / relative).parent.mkdir(parents=True, exist_ok=True)
            (staging / relative).write_text(content)
        load_host_config(staging, answers.host, schema_only=True)
        init_repo(staging, _COMMIT_MESSAGE)
        staging.rename(path)  # Replaces `path` only if it is an empty directory
