"""
The state file, `/var/lib/keystone/state.json`: what keystone did on this machine, the source of truth `apply` reads
(ADR-0011).

`install` writes the first state once its playbook has succeeded, and `apply` appends a generation after each
successful run: a failed run leaves the state as it was. Only keystone writes it, as root, with mode `0600`,
atomically, keeping the previous state as `state.json.bak`. `state_version` covers the whole file: keystone migrates
an older state when it reads it and refuses a newer one.

This module imports nothing else from keystone but its version and its exceptions: the caller builds the state
from the specs, the probes and the plan, and `plan` imports `Managed` to build what a run applies.
"""

import itertools
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from .__version__ import __version__
from .exceptions import StateMissing, StateNotWritten, StateTooNew, StateUnreadable

# ----------------------
# Constants
# ----------------------

_STATE_VERSION = 1
"""The current format of the state file. Raised only on a breaking change, with a migration from the previous one."""
_FIRST_STATE_VERSION = 1
"""The format of the first release: no state keystone wrote has an older one, so `read` never migrates from below it."""
STATE_PATH = Path("var/lib/keystone/state.json")
"""The state file, relative to the root of the system it describes: `/` in `apply`, the target's root in `install`."""
STATE_PATH_BAK = STATE_PATH.with_name("state.json.bak")
"""The state `write` replaced, kept next to it: the only copy of the state before the last write."""
_SYSTEM_ROOT = Path("/")
"""The root of the running system, where `read` always looks: only `apply` reads the state, on the installed system."""
_MAX_GENERATIONS = 20
"""How many generations the state keeps, the last ones: only the last is read, the others are a short history."""


_GPT_DISK_GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
"""A GPT disk GUID as `blkid` prints it, e.g. `5f3c9a1e-7b2d-4e8f-9c61-0a4d2b7e1f33`."""
_MBR_DISK_SIGNATURE = r"[0-9a-f]{8}"
"""An MBR disk signature as `blkid` prints it, without `0x`, e.g. `c6c05edf`."""


# ----------------------
# Helpers
# ----------------------


def _sorted_unique[T: (str, Path)](items: list[T]) -> list[T]:
    """
    Sort a list of names or paths and drop its duplicates, so the same set always gives the same list.

    Args:
        items: The names or paths, in any order.

    Returns:
        The sorted list, each item once.
    """
    return sorted(set(items))


def _migrate(data: dict[str, Any], version: int) -> dict[str, Any]:
    """
    Bring a state written in an older `state_version` to the current one, one version at a time.

    Args:
        data: The state as it was read, not validated.
        version: Its `state_version`.

    Returns:
        The state in the current format, not validated yet. Unchanged when it already is, or when `version` is not a
        version keystone ever wrote: validating it then fails.
    """
    if version < _FIRST_STATE_VERSION:
        return data
    for from_version in range(version, _STATE_VERSION):
        data = _MIGRATIONS[from_version](data)
    return data


def _describe(error: ValidationError) -> str:
    """
    Sum up why the state file doesn't parse or match the models, one `location: message` per error, without the
    values themselves.

    Args:
        error: What pydantic raised.

    Returns:
        The errors, separated by `; `.
    """
    return "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'file'}: {item['msg']}"
        for item in error.errors(include_url=False)
    )


def _fsync_directory(directory: Path) -> None:
    """Make a rename in `directory` survive a crash: the new entry is on disk once its directory is synced."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# ----------------------
# Types
# ----------------------

PartitionTableId = Annotated[str, StringConstraints(pattern=rf"^(?:{_GPT_DISK_GUID}|{_MBR_DISK_SIGNATURE})$")]
"""The identifier of a GPT or `msdos` partition table, lowercase as `blkid` prints it, so `apply` compares it as is."""

_NameSet = Annotated[list[str], AfterValidator(_sorted_unique)]
"""A set of names stored as a sorted list without duplicates: equal sets compare and serialize equal."""
_PathSet = Annotated[list[Path], AfterValidator(_sorted_unique)]
"""A set of paths stored as a sorted list without duplicates: equal sets compare and serialize equal."""

type _Migration = Callable[[dict[str, Any]], dict[str, Any]]

_MIGRATIONS: dict[int, _Migration] = {}
"""
The migration from each `state_version` to the next, keyed by the version it migrates from: `read` applies them in
order, on the raw data, before validating it. Every version from `_FIRST_STATE_VERSION` to `_STATE_VERSION - 1` needs
one; a test checks it.
"""
_RAW_STATE = TypeAdapter(dict[str, Any])
"""Parses the state file as a JSON object without validating it, so its `state_version` is read before the models."""


# ----------------------
# Models
# ----------------------


class _StateModel(BaseModel):
    """Base of the state's models: a field keystone doesn't know is refused, never dropped on the next write."""

    model_config = ConfigDict(extra="forbid")


class InstalledDisk(_StateModel):
    """
    The disk `install` partitioned (ADR-0012): its partition table identifier, which `apply` compares, and a stable
    path to name it in messages, never compared.
    """

    ptuuid: PartitionTableId
    stable_path: str


class InstallRecord(_StateModel):
    """
    What `install` decided, never changed afterwards: the install snapshot (`InstallSpec.snapshot()`, plain data never
    validated back), the installed disk and the name of the user account it created.
    """

    snapshot: dict[str, Any]
    disk: InstalledDisk
    user: str  # Just str, user is already validated by contract


class AuthorizedKey(_StateModel):
    """
    An SSH public key keystone authorized, and the user whose `authorized_keys` holds it. Frozen, so a set of them
    can drop duplicates.
    """

    model_config = ConfigDict(frozen=True)

    user: str
    key: str


class Managed(_StateModel):
    """
    What a run applied because the config declares it, which `apply` removes once the config no longer does (ADR-0004,
    ADR-0011): packages (base packages never included), services, authorized SSH keys, and files named after a config
    value.

    Each list is sorted and without duplicates, whatever order it is given in, so two runs that apply the same thing
    give equal `Managed`s (`State.is_unchanged`) and the same file.
    """

    packages: _NameSet
    services: _NameSet
    authorized_keys: list[AuthorizedKey]
    files: _PathSet

    @field_validator("authorized_keys")
    @classmethod
    def sort_authorized_keys(cls, keys: list[AuthorizedKey]) -> list[AuthorizedKey]:
        """
        Sort the authorized keys by user, then key, and drop duplicates, like the other lists.

        Args:
            keys: The keys, in any order.

        Returns:
            The sorted keys, each once.
        """
        return sorted(set(keys), key=lambda authorized: (authorized.user, authorized.key))


class Generation(_StateModel):
    """
    One successful run: its number (1 for `install`), the config repo commit it applied, the keystone version, when it
    finished (UTC) and what it applied (`Managed`).
    """

    number: int
    commit: str
    keystone_version: str
    applied_at: AwareDatetime
    managed: Managed


class State(_StateModel):
    """
    What keystone did on this machine: the install config and disk it installed, and every successful run since.

    - `install`: decided once by `install` and never changed: the install snapshot (`InstallSpec.snapshot()`), the
      installed disk's identity (ADR-0012) and the user account.
    - `generations`: one per successful run that changed something, oldest first, the last 20 only, each with what it
      applied from the config (`managed`, ADR-0004). Never empty; the numbers grow, and the last one describes the
      last completed run.

    It holds no secret: it is built from the specs and probes, never from the `Plan`, whose secrets must stay out of
    any file keystone writes.
    """

    state_version: Literal[1]
    install: InstallRecord
    generations: Annotated[list[Generation], Field(min_length=1)]

    @model_validator(mode="after")
    def check_generation_numbers(self) -> "State":
        """
        Refuse generations whose numbers don't grow: `apply` reads the last one as the last completed run.

        Raises:
            PydanticCustomError: If a generation's number isn't greater than the one before it.
        """
        for previous, generation in itertools.pairwise(self.generations):
            if generation.number <= previous.number:
                raise PydanticCustomError(
                    "generation_number_not_increasing",
                    "generation {number} comes after generation {previous}",
                    {"number": generation.number, "previous": previous.number},
                )
        return self

    @staticmethod
    def _build_generation(number: int, managed: Managed, commit: str) -> Generation:
        """
        Build the generation of a run that just succeeded: this keystone version, finished now.

        Args:
            number: Its number: 1 for `install`, the last generation's plus one for `apply`.
            managed: What the run applied because the config declares it (`Plan.managed`).
            commit: The config repo commit it applied.

        Returns:
            The generation.
        """
        return Generation(
            number=number,
            commit=commit,
            keystone_version=__version__,
            applied_at=datetime.now(UTC),
            managed=managed,
        )

    def is_unchanged(self, managed: Managed, commit: str) -> bool:
        """
        Tell whether a run changed nothing the state records, so `apply` adds no generation and doesn't write it.

        The commit alone isn't enough: with the same config, `managed` changes with keystone's version (a role that
        derives another package) and with the machine (the video drivers `auto` picks).

        Args:
            managed: What the run applied because the config declares it (`Plan.managed`).
            commit: The config repo commit the run applied.

        Returns:
            True if both equal the last generation's.
        """
        last = self.generations[-1]
        return last.commit == commit and last.managed == managed

    @classmethod
    def new(cls, install: InstallRecord, managed: Managed, commit: str) -> "State":
        """
        Build the state a successful `install` leaves: what it decided, and generation 1.

        Args:
            install: The install snapshot, the installed disk and the user account.
            managed: What the install applied because the config declares it (`Plan.managed`).
            commit: The config repo commit it installed.

        Returns:
            The state, with one generation: number 1, this keystone version, finished now.
        """
        return cls(
            state_version=_STATE_VERSION,
            install=install,
            generations=[cls._build_generation(number=1, commit=commit, managed=managed)],
        )

    def with_generation(self, managed: Managed, commit: str) -> "State":
        """
        Build the state a successful `apply` leaves: this one with one more generation, keeping only the last
        `_MAX_GENERATIONS` (20). This state is left unchanged. `apply` calls it only when `is_unchanged` is false.

        Args:
            managed: What the run applied because the config declares it (`Plan.managed`).
            commit: The config repo commit it applied.

        Returns:
            A copy of this state, `install` as it was, with a new last generation: the next number, this keystone
            version, finished now. The oldest generations past the last 20 are dropped; numbers keep counting.
        """
        generation = self._build_generation(self.generations[-1].number + 1, managed, commit)
        return self.model_copy(update={"generations": [*self.generations, generation][-_MAX_GENERATIONS:]})

    @classmethod
    def read(cls) -> "State":
        """
        Read the state file of the running system and validate it, migrating it first if an older keystone wrote it.

        The migrations run on the raw data, one `state_version` at a time, before validating the result against the
        current models. The migrated state is only written with the next generation: reading never changes the file.

        Returns:
            The state, in the current format.

        Raises:
            StateMissing: If there is no state file: keystone didn't install this machine, or its state is lost.
            StateTooNew: If a newer keystone wrote it: this one can't know what its fields mean, and would drop them.
            StateUnreadable: If the file can't be read, isn't JSON or doesn't match the models.
        """
        path = _SYSTEM_ROOT / STATE_PATH
        try:
            raw = path.read_bytes()
        except FileNotFoundError as err:
            raise StateMissing(path) from err
        except OSError as err:
            raise StateUnreadable(path, err.strerror or str(err)) from err

        try:
            # The version is read before the models: validated first, a newer state would fail on its unknown fields
            # and report "unreadable" instead of "update keystone". A missing or non-integer one is left to the models
            data = _RAW_STATE.validate_json(raw)
            version = data.get("state_version")
            if isinstance(version, int):
                if version > _STATE_VERSION:
                    raise StateTooNew(path, version, _STATE_VERSION, __version__)
                # A no-op for a state already in the current version: `_migrate` only runs the steps it lacks
                data = _migrate(data, version)
            return cls.model_validate(data)
        except ValidationError as err:
            raise StateUnreadable(path, _describe(err)) from err

    def write(self, root: Path = _SYSTEM_ROOT) -> None:
        """
        Write the state file under `root`, replacing the one there, so it is either the old state or the new one.

        Writes a temporary file in the same directory with mode `0600`, `fsync`s it, renames it over `state.json` and
        `fsync`s the directory, so the rename survives a crash. The state it replaces is kept as `state.json.bak`.
        Creates the directory, mode `0700`, on the first write.

        Args:
            root: The root of the system it describes: the running system's in `apply`, the target's, still mounted, in
                `install`.

        Raises:
            StateNotWritten: If the file can't be written, e.g. a full disk; the previous state is left as it was.
        """
        path = root / STATE_PATH

        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # In the same directory, so the rename below stays on one file system, where it is atomic. The file is
            # created with mode 0600, and deleted on the way out if anything fails before the rename
            with tempfile.NamedTemporaryFile(
                "w", dir=path.parent, prefix=f".{path.name}.", delete_on_close=False, encoding="utf-8"
            ) as temp:
                temp.write(self.model_dump_json(indent=4))
                # `flush` hands Python's buffer to the kernel, `fsync` gets it to the disk. Without both, a crash
                # right after the rename could leave `state.json` pointing to an empty file
                temp.flush()
                os.fsync(temp.fileno())

                # A hard link, not a rename of `state.json` to `.bak`: `state.json` exists at every moment, so a crash
                # here never leaves the machine without a state (`apply` would then refuse it as never installed)
                if path.exists():
                    backup = root / STATE_PATH_BAK
                    backup.unlink(missing_ok=True)
                    backup.hardlink_to(path)

                Path(temp.name).replace(path)
            # The rename lives in the directory: until the directory is on disk, a crash can undo it
            _fsync_directory(path.parent)

        except OSError as err:
            raise StateNotWritten(path, err.strerror or str(err)) from err
