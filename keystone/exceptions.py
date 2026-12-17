"""
Custom exception classes used across the project.

Exit codes, one range per area:

- 10-29: config files, the config repo and the CLI
- 30: config validation
- 40-49: schema and keystone versions
- 70: unexpected error (a keystone bug)
- 99: a KeystoneException without its own code
- 100-109: probes of the live system
- 130: interrupted (Ctrl-C)
"""

import shlex

from pydantic import ValidationError

# TODO: Dinamically calculate the `ERROR_KEYBOARD_INTERRUPTED` by calculating the exit signal + 127

ERROR_UNEXPECTED = 70  # EX_SOFTWARE (sysexits.h): internal software error
ERROR_VALIDATION_ERROR = 30
ERROR_KEYBOARD_INTERRUPTED = 130


class _BaseException(Exception):
    """
    Private base class to build all application-specific exceptions.

    Provides a standard message and exit code for controlled termination
    of the CLI program when an expected error occurs.

    All subclasses should define its own `exit_code`.
    """

    exit_code = 99

    def __init__(self, msg: str) -> None:
        _exception_name = type(self).__name__

        self.msg = f"{_exception_name}: {msg}"
        super().__init__(self.msg)

    def __repr__(self) -> str:
        """
        String representation of the exception.
        """
        return f"[{self.__class__.__name__}] {self.msg}"


class KeystoneException(_BaseException):
    """
    Base class to build all handled exceptions in the application.

    This class inherits all behavior from `_BaseException`, but exists only
    to provide a clean and conventional name to catch in application code.
    """

    pass


class ConfigFileNotFound(KeystoneException):
    """Raised when a config file is missing: in a config repo, a host without one of its files."""

    exit_code = 10


class UnreadableConfigFile(KeystoneException):
    """Raised when the config file provided by user cannot be readen."""

    exit_code = 11


class InvalidYAMLConfigFile(KeystoneException):
    """Raised when the config file provided does not support YAML parsing."""

    exit_code = 12


class InvalidConfig(KeystoneException):
    """
    Raised when config files don't validate against their models.

    Carries the `ValidationError` of every file that failed, keyed by its path relative to the repo, so the CLI can
    group the problems per file.
    """

    exit_code = ERROR_VALIDATION_ERROR

    def __init__(self, errors: dict[str, ValidationError]) -> None:
        self.errors = errors
        count = sum(error.error_count() for error in errors.values())
        plural = "error" if count == 1 else "errors"
        super().__init__(f"{count} validation {plural} in {', '.join(errors)}")


class InvalidRepo(KeystoneException):
    """
    Raised when the config repo can't be used: not a directory, no manifest, not a git repo, an unsupported URL, a
    failed clone, or git missing.
    """

    exit_code = 13


class HostNotFound(KeystoneException):
    """Raised when the requested host has no directory under `hosts/` in the config repo."""

    exit_code = 14


class UncommittedChanges(KeystoneException):
    """Raised when the config repo has changes that are not committed: only committed config is installed."""

    exit_code = 15


class RefNotFound(KeystoneException):
    """Raised when `--ref` names no branch, tag or commit of the config repo."""

    exit_code = 16


class RepoPathNotEmpty(KeystoneException):
    """Raised when `keystone init` is given a path that exists and is not an empty directory: it never overwrites."""

    exit_code = 17


class NoDiskFound(KeystoneException):
    """Raised when `keystone init` finds no disk to install to on this machine."""

    exit_code = 18


class InstallationFailed(KeystoneException):
    """Raised when Ansible returns a non-successful status."""

    exit_code = 20


class NotArchISOEnvironment(KeystoneException):
    """Raised when running the install script from outside an Arch ISO."""

    exit_code = 21


class MutuallyExclusiveOpts(KeystoneException):
    """Raised when user set mutually exclusive options together."""

    exit_code = 22


class UnsupportedSchemaVersion(KeystoneException):
    """Raised when the repo manifest declares a config schema this keystone version can't read."""

    exit_code = 40


class IncompatibleKeystoneVersion(KeystoneException):
    """Raised when the installed keystone version is outside the specifier the repo manifest requires."""

    exit_code = 41


class CommandFailed(KeystoneException):
    """
    Base class for an external command keystone runs that fails, or that isn't installed.

    Carries the command, its exit code and what it printed on stderr. Never raised itself: each subclass names who ran
    the command, and has its own exit code.
    """

    def __init__(self, command: list[str], returncode: int | None, stderr: str, msg: str | None = None) -> None:
        """
        Args:
            command: The command line that failed, e.g. `["lsblk", "--json"]`.
            returncode: Its exit code, or None when it never ran because it isn't installed.
            stderr: What it printed on stderr.
            msg: A message built by a subclass, instead of the generic one.
        """
        self.command = command
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(msg or f"`{shlex.join(command)}` failed (exit {returncode}): {stderr.strip()}")


class ProbeFailed(CommandFailed):
    """
    Raised when a command the `probe` module runs to inspect the live system fails, so the probe can't tell what is
    there.

    Probes never report "nothing found" when they couldn't look: a failed `lsblk` isn't a missing disk. Subclasses
    cover failures that need their own advice.
    """

    exit_code = 100


class ProbeToolMissing(ProbeFailed):
    """Raised when a command a probe runs isn't installed. Carries the package that provides it."""

    exit_code = 101

    def __init__(self, command: list[str], package: str) -> None:
        self.package = package
        super().__init__(command, None, "", f"`{command[0]}` isn't installed: install the `{package}` package")


class VolumeGroupsUnreadable(ProbeFailed):
    """
    Raised when `pvs` can't list the LVM volume groups of this machine, e.g. when keystone doesn't run as root.

    Validation needs them to check that an install leaves the volume groups of other disks alone.
    """

    exit_code = 102

    def __init__(self, command: list[str], returncode: int | None, stderr: str) -> None:
        super().__init__(
            command,
            returncode,
            stderr,
            "Can't list the LVM volume groups of this machine, so keystone can't check that the install leaves those "
            f"of other disks alone. Run keystone as root. `{shlex.join(command)}` said: {stderr.strip()}",
        )
