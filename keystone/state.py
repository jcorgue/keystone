"""
The state file, `/var/lib/keystone/state.json`: what keystone did on this machine, the source of truth `apply` reads
(ADR-0011).

`install` writes the first state once its playbook has succeeded, and `apply` appends a generation after each
successful run: a failed run leaves the state as it was. Only keystone writes it, as root, with mode `0600`,
atomically, keeping the previous state as `state.json.bak`. `state_version` covers the whole file: keystone migrates
an older state when it reads it and refuses a newer one.

This module imports nothing else from keystone but its version: the caller builds the state from the specs,
the probes and the plan, and `plan` imports `Managed` to build what a run applies.
"""

import itertools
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
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from .__version__ import __version__

_STATE_VERSION = 1
"""The current format of the state file. Raised only on a breaking change, with a migration from the previous one."""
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
PartitionTableId = Annotated[str, StringConstraints(pattern=rf"^(?:{_GPT_DISK_GUID}|{_MBR_DISK_SIGNATURE})$")]
"""The identifier of a GPT or `msdos` partition table, lowercase as `blkid` prints it, so `apply` compares it as is."""


def _sorted_unique[T: (str, Path)](items: list[T]) -> list[T]:
    """
    Sort a list of names or paths and drop its duplicates, so the same set always gives the same list.

    Args:
        items: The names or paths, in any order.

    Returns:
        The sorted list, each item once.
    """
    return sorted(set(items))


_NameSet = Annotated[list[str], AfterValidator(_sorted_unique)]
"""A set of names stored as a sorted list without duplicates: equal sets compare and serialize equal."""
_PathSet = Annotated[list[Path], AfterValidator(_sorted_unique)]
"""A set of paths stored as a sorted list without duplicates: equal sets compare and serialize equal."""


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
        raise NotImplementedError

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
        raise NotImplementedError
