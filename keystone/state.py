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

from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints

_STATE_VERSION = 1
"""The current format of the state file. Raised only on a breaking change, with a migration from the previous one."""
STATE_PATH = Path("var/lib/keystone/state.json")
"""The state file, relative to the root of the system it describes: `/` in `apply`, the target's root in `install`."""
STATE_PATH_BAK = STATE_PATH.with_name("state.json.bak")
_SYSTEM_ROOT = Path("/")
"""The root of the running system, where `read` always looks: only `apply` reads the state, on the installed system."""


_GPT_DISK_GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
"""A GPT disk GUID as `blkid` prints it, e.g. `5f3c9a1e-7b2d-4e8f-9c61-0a4d2b7e1f33`."""
_MBR_DISK_SIGNATURE = r"[0-9a-f]{8}"
"""An MBR disk signature as `blkid` prints it, without `0x`, e.g. `c6c05edf`."""
PartitionTableId = Annotated[str, StringConstraints(pattern=rf"^(?:{_GPT_DISK_GUID}|{_MBR_DISK_SIGNATURE})$")]
"""The identifier of a GPT or `msdos` partition table, lowercase as `blkid` prints it, so `apply` compares it as is."""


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
    SSH's public key and the user which it belongs to.
    """

    user: str
    key: str


class Managed(_StateModel):
    """
    What a run applied because the config declares it, which `apply` removes once the config no longer does (ADR-0004,
    ADR-0011): packages (base packages never included), services, authorized SSH keys, and files named after a config
    value.
    """

    packages: list[str]
    services: list[str]
    authorized_keys: list[AuthorizedKey]
    files: list[Path]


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
    - `generations`: one per successful run, each with what it applied from the config (`managed`, ADR-0004).

    It holds no secret: it is built from the specs and probes, never from the `Plan`, whose secrets must stay out of
    any file keystone writes.
    """

    state_version: Literal[1] = _STATE_VERSION
    install: InstallRecord
    generations: list[Generation]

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
        raise NotImplementedError

    def with_generation(self, managed: Managed, commit: str) -> "State":
        """
        Build the state a successful `apply` leaves: this one with one more generation. This state is left unchanged.

        Args:
            managed: What the run applied because the config declares it (`Plan.managed`).
            commit: The config repo commit it applied.

        Returns:
            A copy of this state, `install` as it was, with a new last generation: the next number, this keystone
            version, finished now.
        """
        raise NotImplementedError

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
