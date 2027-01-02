"""
Custom exception classes used across the project.

Exit codes, one range per area:

- 10-29: config files and the CLI
- 30: config validation
- 40-49: schema and keystone versions
- 50-69: the config repo and git
- 70: unexpected error (a keystone bug)
- 80-89: the state file
- 99: a KeystoneException without its own code
- 100-109: probes of the live system
- 130: interrupted (Ctrl-C)
"""

import shlex
import signal
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic_core import ErrorDetails

ERROR_UNEXPECTED = 70  # EX_SOFTWARE (sysexits.h): internal software error
ERROR_VALIDATION_ERROR = 30
ERROR_KEYBOARD_INTERRUPTED = 128 + signal.SIGINT  # A process killed by signal N exits with 128 + N in the shell: 130


class _BaseException(Exception):
    """
    Private base class to build all application-specific exceptions.

    Provides a standard message and exit code for controlled termination
    of the CLI program when an expected error occurs.

    Every exception that is raised defines its own `exit_code`. A family base, never raised itself, keeps this one.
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


class ConfigFileNotFound(KeystoneException):
    """Raised when a config file doesn't exist. Carries its path."""

    exit_code = 10

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"'{path}' does not exist")


class UnreadableConfigFile(KeystoneException):
    """Raised when a config file exists but can't be read, e.g. a permissions problem. Carries its path and why."""

    exit_code = 11

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"Could not read '{path}': {reason}")


class InvalidYAMLConfigFile(KeystoneException):
    """Base class for a config file that doesn't hold a YAML mapping. Carries its path. Never raised itself."""

    def __init__(self, path: Path, msg: str) -> None:
        self.path = path
        super().__init__(msg)


class MalformedYAMLConfigFile(InvalidYAMLConfigFile):
    """Raised when a config file isn't valid YAML. Carries the parser's error."""

    exit_code = 12

    def __init__(self, path: Path, error: str) -> None:
        self.error = error
        super().__init__(path, f"File '{path}' is not valid YAML: {error}")


class EmptyConfigFile(InvalidYAMLConfigFile):
    """Raised when a config file is empty, or holds only comments."""

    exit_code = 13

    def __init__(self, path: Path) -> None:
        super().__init__(path, f"File '{path}' is empty")


class ConfigFileNotMapping(InvalidYAMLConfigFile):
    """Raised when a config file is valid YAML but not a mapping, e.g. a list. Carries the type it holds."""

    exit_code = 15

    def __init__(self, path: Path, found: str) -> None:
        self.found = found
        super().__init__(path, f"File '{path}' must contain a YAML mapping, found {found}")


class DuplicateKey(InvalidYAMLConfigFile):
    """Raised when a config file sets a key twice in the same section. Carries the key and the line of each."""

    exit_code = 29

    def __init__(self, path: Path, key: str, lines: tuple[int, int]) -> None:
        self.key = key
        self.lines = lines
        super().__init__(path, f"File '{path}' sets `{key}` twice, in lines {lines[0]} and {lines[1]}")


class InvalidImports(KeystoneException):
    """Raised when the `imports` of a config file aren't file paths. Carries the file and the type found instead."""

    exit_code = 16

    def __init__(self, path: Path, found: str) -> None:
        self.path = path
        self.found = found
        super().__init__(f"`imports` in '{path}' must be a list of file paths, found {found}")


class ImportCycle(KeystoneException):
    """Raised when a config file imports itself, directly or through others. Carries the files from it back to it."""

    exit_code = 17

    def __init__(self, chain: tuple[Path, ...]) -> None:
        self.chain = chain
        super().__init__(f"Config files import each other in a cycle: {' -> '.join(str(path) for path in chain)}")


class ImportOutsideHosts(KeystoneException):
    """Raised when a config file imports one outside `hosts/`. Carries the importing file and the path as written."""

    exit_code = 19

    def __init__(self, path: Path, imported: str) -> None:
        self.path = path
        self.imported = imported
        super().__init__(f"'{path}' imports '{imported}', which is outside the repo's `hosts/` directory")


class ConfigOutsideHosts(KeystoneException):
    """Raised when a `config.yml` is a symlink to something outside `hosts/`. Carries the file and where it leads."""

    exit_code = 28

    def __init__(self, path: Path, target: Path) -> None:
        self.path = path
        self.target = target
        super().__init__(f"'{path}' leads to '{target}', which is outside the repo's `hosts/` directory")


class ConflictingValues(KeystoneException):
    """
    Raised when config files of the same host set a key to values that don't add up. Carries the path of the key and the
    files that set it.
    """

    exit_code = 27

    def __init__(self, key_path: tuple[str, ...], files: list[Path]) -> None:
        self.key_path = key_path
        self.files = files
        names = ", ".join(f"'{file}'" for file in files)
        super().__init__(f"`{'.'.join(key_path)}` is set in several files, and only lists and sections add up: {names}")


class InvalidConfig(KeystoneException):
    """
    Raised when config files don't validate against their models.

    Carries Pydantic's errors (`ValidationError.errors()`) of every file that failed, keyed by its path relative to the
    repo, so the CLI can group the problems per file.
    """

    exit_code = ERROR_VALIDATION_ERROR

    def __init__(self, errors: dict[str, list[ErrorDetails]]) -> None:
        self.errors = errors
        count = sum(len(file_errors) for file_errors in errors.values())
        plural = "error" if count == 1 else "errors"
        super().__init__(f"{count} validation {plural} in {', '.join(errors)}")


class HostNotFound(KeystoneException):
    """
    Raised when the requested host has no directory under `hosts/` in the config repo. Carries the host, the directory
    searched and the hosts it has.
    """

    exit_code = 14

    def __init__(self, host: str, hosts_dir: Path, available: list[str]) -> None:
        self.host = host
        self.hosts_dir = hosts_dir
        self.available = available
        hosts = ", ".join(available) if available else "none"
        super().__init__(f"Host '{host}' not found in '{hosts_dir}'. Available hosts: {hosts}")


class NoDiskFound(KeystoneException):
    """Raised when `keystone init` finds no disk to install to on this machine."""

    exit_code = 18

    def __init__(self) -> None:
        super().__init__("No disk found on this machine to install to")


class InstallationFailed(KeystoneException):
    """
    Raised when the Ansible run of an install doesn't succeed. Carries ansible-runner's status and exit code, where
    the run stopped, and the command that resumes it.
    """

    exit_code = 20

    def __init__(
        self,
        status: str,
        rc: int | None,
        failed_role: str | None = None,
        failed_task: str | None = None,
        resume_command: list[str] | None = None,
    ) -> None:
        """
        Args:
            status: ansible-runner's final status, e.g. `failed` or `timeout`.
            rc: The playbook's exit code; None if it never ran.
            failed_role: The role of the task that stopped the run; None if it is outside a role or unknown.
            failed_task: The task that stopped the run; None if unknown (e.g. a timeout).
            resume_command: The `install` command that resumes from `failed_role` (`--from`); None when the run can
                only be repeated: the task is outside a role, or none is known.
        """
        self.status = status
        self.rc = rc
        self.failed_role = failed_role
        self.failed_task = failed_task
        self.resume_command = resume_command

        msg = f"Installation {status} (rc={rc})"
        if failed_task is not None:
            where = f"role '{failed_role}', task" if failed_role is not None else "task"
            msg += f" in {where} '{failed_task}'"
        if resume_command is not None:
            msg += f".\nFix the cause, then resume from that role with:\n\n  {shlex.join(resume_command)}"
        elif failed_task is not None:
            msg += ".\nFix the cause, then run the install again."
        super().__init__(msg)


class NotArchISOEnvironment(KeystoneException):
    """Raised when `keystone install` runs outside the official Arch Linux live ISO."""

    exit_code = 21

    def __init__(self) -> None:
        super().__init__("You must run the script from an official Arch Linux live ISO.")


class MutuallyExclusiveOpts(KeystoneException):
    """Raised when two options that can't go together are given. Carries both."""

    exit_code = 22

    def __init__(self, first: str, second: str) -> None:
        self.options = (first, second)
        super().__init__(f"{first} and {second} are mutually exclusive.")


class CloneToRemoteRepo(KeystoneException):
    """Raised when `--clone-to` is given for a repo URL: only a local repo gets a working copy."""

    exit_code = 23

    def __init__(self) -> None:
        super().__init__("--clone-to is only for a local repo: a URL gets no working copy.")


class UnusableKeystonePackage(KeystoneException):
    """
    Base class for a keystone package that `keystone install` can't install on the target: the one `bootstrap.sh`
    built on the ISO, so the installed system gets the keystone that installed it. Carries its path. Never raised
    itself.
    """

    def __init__(self, path: Path, msg: str) -> None:
        self.path = path
        super().__init__(msg)


class KeystonePackageMissing(UnusableKeystonePackage):
    """Raised when the package `bootstrap.sh` builds isn't there, e.g. when keystone wasn't installed with it."""

    exit_code = 24

    def __init__(self, path: Path) -> None:
        super().__init__(
            path,
            f"The keystone package to install on the target isn't at '{path}'. Install keystone with bootstrap.sh.",
        )


class KeystonePackageVersionMismatch(UnusableKeystonePackage):
    """Raised when the package `bootstrap.sh` built isn't the version of the running keystone. Carries both."""

    exit_code = 25

    def __init__(self, path: Path, package_version: str, running_version: str) -> None:
        self.package_version = package_version
        self.running_version = running_version
        super().__init__(
            path,
            f"The keystone package at '{path}' is version {package_version}, but keystone {running_version} is "
            "running: the target would get another keystone. Run bootstrap.sh again to rebuild it.",
        )


class InstalledDiskUnidentified(KeystoneException):
    """
    Raised when the install succeeded but its disk has no partition table identifier to record (ADR-0012), so the
    state can't be written and `apply` would refuse the machine. Carries the disk.
    """

    exit_code = 26

    def __init__(self, disk: str) -> None:
        self.disk = disk
        super().__init__(
            f"The install succeeded, but '{disk}' has no partition table to identify it by, so keystone wrote no state "
            f"and `keystone apply` will refuse this machine. Check that the install partitioned '{disk}', then "
            "reinstall."
        )


class UnsupportedSchemaVersion(KeystoneException):
    """
    Raised when the repo manifest declares a config schema this keystone version can't read. Carries the schema found,
    the schemas supported and the installed version.
    """

    exit_code = 40

    def __init__(self, found: int, supported: list[int], installed: str) -> None:
        self.found = found
        self.supported = sorted(supported)
        self.installed = installed
        super().__init__(
            f"The repo uses config schema {found}, but keystone {installed} only reads schema "
            f"{', '.join(str(version) for version in self.supported)}: {self.hint}"
        )

    @property
    def hint(self) -> str:
        """What to do about it, which depends on whether the schema is newer or older than the supported ones."""
        return "update keystone" if self.found > max(self.supported) else "migrate the repo to a supported schema"


class IncompatibleKeystoneVersion(KeystoneException):
    """
    Raised when the installed keystone version is outside the specifier the repo manifest requires. Carries both.
    """

    exit_code = 41

    def __init__(self, required: SpecifierSet, installed: Version) -> None:
        self.required = required
        self.installed = installed
        super().__init__(f"The repo requires keystone '{required}', but {installed} is installed: {self.hint}")

    @property
    def hint(self) -> str:
        """
        What to do about it, which depends on whether the installed keystone is too old or too new (ADR-0016).

        An older one may lack something the repo uses, so changing the requirement wouldn't help. A newer one keeps
        reading the repo, so only the requirement is in the way.
        """
        for condition in self.required:
            # `===` compares plain text, which needn't be a version
            if condition.operator == "===" or self.installed in condition:
                continue
            # `==0.4.*` isn't a version either, but what comes before the wildcard is
            if self.installed < Version(condition.version.removesuffix(".*")):
                return "update keystone"
        return "update the 'keystone' requirement in keystone.yml"


class InvalidRepo(KeystoneException):
    """Base class for a config repo keystone can't read. Carries its path. Never raised itself."""

    def __init__(self, path: Path, msg: str) -> None:
        self.path = path
        super().__init__(msg)


class RepoNotADirectory(InvalidRepo):
    """Raised when the config repo given doesn't exist or isn't a directory."""

    exit_code = 50

    def __init__(self, path: Path) -> None:
        super().__init__(path, f"'{path}' is not a directory")


class RepoWithoutManifest(InvalidRepo):
    """Raised when the config repo given has no manifest at its root, so it isn't a keystone config repo."""

    exit_code = 51

    def __init__(self, path: Path) -> None:
        # keystone.yml is loader.MANIFEST_FILE, which this module can't import: a test keeps them in step. The command
        # goes without a path because `path` may be a temporary clone (of a URL or a `--ref`), where it would be useless
        super().__init__(
            path,
            f"'{path}' is not a keystone config repo: there is no keystone.yml at its root. To turn a repo of yours "
            "into one, run `keystone init --manifest-only` at its root and commit the file",
        )


class RepoNotGitRoot(InvalidRepo):
    """Raised when the config repo given isn't the root of a git repository, so nothing in it is committed."""

    exit_code = 52

    def __init__(self, path: Path) -> None:
        super().__init__(path, f"'{path}' is not the root of a git repository, and only committed config is installed")


class RepoFileMissing(InvalidRepo):
    """
    Raised when a host of the config repo, or `common`, has no `config.yml`, so the repo doesn't have the expected
    layout. Carries the repo and the missing file, relative to it.
    """

    exit_code = 60

    def __init__(self, path: Path, file: str) -> None:
        self.file = file
        # The names are loader's MANIFEST_FILE, HOSTS_DIR and CONFIG_FILE: a test keeps them in step
        super().__init__(
            path,
            f"'{path}' doesn't have the layout of a config repo: {file} is missing. A config repo needs keystone.yml, "
            "and hosts/<host>/config.yml for each host",
        )


class UncommittedChanges(KeystoneException):
    """
    Raised when the config repo has changes that are not committed: only committed config is installed. Carries the
    repo and the paths that differ, relative to it.
    """

    exit_code = 53

    def __init__(self, path: Path, paths: list[str]) -> None:
        self.path = path
        self.paths = paths
        super().__init__(f"Commit (or discard) these changes in '{path}' before installing: {', '.join(paths)}")


class RepoPathNotEmpty(KeystoneException):
    """
    Raised when `keystone init` is given a path that exists and is not an empty directory: it never overwrites.
    Carries the path.
    """

    exit_code = 61

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"'{path}' already exists and is not an empty directory: choose another path")


class ManifestAlreadyExists(KeystoneException):
    """
    Raised when the manifest of a config repo is about to be created and there is already one: keystone never overwrites
    it. Carries its path.
    """

    exit_code = 62

    def __init__(self, path: Path) -> None:
        self.path = path
        super().__init__(f"'{path}' already exists, and keystone never overwrites it")


class RepoNotWritten(KeystoneException):
    """
    Raised when `keystone init` can't write a config repo, or its manifest, where it was asked to, e.g. a directory the
    user has no permission on or a read-only file system. Carries the path and why.
    """

    exit_code = 63

    def __init__(self, path: Path, reason: str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"Could not write '{path}': {reason}")


class RefNotFound(KeystoneException):
    """Raised when `--ref` names no branch, tag or commit of the config repo. Carries the ref and the repo."""

    exit_code = 54

    def __init__(self, ref: str, source: str) -> None:
        self.ref = ref
        self.source = source
        super().__init__(f"Ref '{ref}' not found in '{source}': use a branch, a tag or a commit")


class UnsupportedRepoURL(KeystoneException):
    """
    Base class for a repo URL keystone can't clone: only `https://` URLs without credentials are. Never raised itself.

    Never carries the URL: it may hold credentials.
    """


class SSHRepoURL(UnsupportedRepoURL):
    """Raised when the config repo is an SSH URL: SSH would need keys on the live ISO."""

    exit_code = 55

    def __init__(self) -> None:
        super().__init__("SSH URLs are not supported: remote repos must be https:// URLs")


class UnsupportedURLScheme(UnsupportedRepoURL):
    """Raised when the config repo is a URL whose scheme isn't `https`. Carries the scheme."""

    exit_code = 56

    def __init__(self, scheme: str) -> None:
        self.scheme = scheme
        super().__init__(f"{scheme}:// URLs are not supported: remote repos must be https:// URLs")


class RepoURLWithCredentials(UnsupportedRepoURL):
    """Raised when the config repo URL holds credentials, which would end up on git's command line and in logs."""

    exit_code = 57

    def __init__(self) -> None:
        super().__init__("The repo URL must not contain credentials: private repos are not supported yet")


class GitFailed(CommandFailed):
    """Raised when a git command keystone runs on the config repo fails. Also carries what keystone was doing."""

    exit_code = 58

    def __init__(
        self, command: list[str], returncode: int | None, stderr: str, action: str, msg: str | None = None
    ) -> None:
        """
        Args:
            command: The git command line that failed.
            returncode: Its exit code, or None when git isn't installed (see `GitMissing`).
            stderr: What it printed on stderr.
            action: What keystone was doing, completing "git can't ...", e.g. `clone 'https://example.com/c.git'`.
            msg: A message built by a subclass, instead of the generic one.
        """
        self.action = action
        super().__init__(command, returncode, stderr, msg or f"git can't {action}: {stderr.strip()}")


class GitMissing(GitFailed):
    """Raised when git isn't installed."""

    exit_code = 59

    def __init__(self, command: list[str], action: str) -> None:
        super().__init__(
            command, None, "", action, f"git isn't installed, so it can't {action}: install the `git` package"
        )


class StateFileError(KeystoneException):
    """
    Base class for a state file keystone can't use (ADR-0011): missing, written by a newer keystone, unreadable or
    not written. Carries its path. Never raised itself.
    """

    def __init__(self, path: Path, msg: str) -> None:
        self.path = path
        super().__init__(msg)


class StateMissing(StateFileError):
    """
    Raised when the machine has no state file: keystone didn't install it, or its state is lost. In the first release
    the only way out is to reinstall.
    """

    exit_code = 80

    def __init__(self, path: Path) -> None:
        super().__init__(
            path,
            f"There is no keystone state at '{path}': keystone didn't install this machine, or its state is lost. "
            "keystone only manages machines it installed: reinstall it with `keystone install`",
        )


class StateTooNew(StateFileError):
    """
    Raised when the state file was written by a newer keystone, in a `state_version` this one doesn't know: it can't
    tell what its fields mean, and would drop them on the next write. Carries the version found, the newest one
    supported and the installed keystone version.
    """

    exit_code = 81

    def __init__(self, path: Path, found: int, supported: int, installed: str) -> None:
        self.found = found
        self.supported = supported
        self.installed = installed
        super().__init__(
            path,
            f"'{path}' has state version {found}, written by a newer keystone, but keystone {installed} only reads up "
            f"to version {supported}: update keystone",
        )


class StateUnreadable(StateFileError):
    """
    Raised when the state file exists but can't be used: it can't be read, isn't JSON, or doesn't match the state's
    models. Carries why.
    """

    exit_code = 82

    def __init__(self, path: Path, reason: str) -> None:
        self.reason = reason
        super().__init__(
            path,
            f"Could not read the keystone state '{path}': {reason}. The state before the last write is kept next to "
            "it as state.json.bak",
        )


class StateNotWritten(StateFileError):
    """
    Raised when the state file can't be written, e.g. a full disk or a read-only file system. The previous state, if
    any, is left as it was. Carries why.
    """

    exit_code = 83

    def __init__(self, path: Path, reason: str) -> None:
        self.reason = reason
        super().__init__(path, f"Could not write the keystone state '{path}': {reason}. The file was left as it was")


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


class PackageDatabasesMissing(ProbeFailed):
    """
    Raised when pacman can't resolve packages because its sync databases were never downloaded (`pacman -Sy`), e.g. on
    the Arch ISO before `bootstrap.sh` or in a fresh container: every name is then "not found".
    """

    exit_code = 103

    def __init__(self, command: list[str], returncode: int | None, stderr: str) -> None:
        super().__init__(
            command,
            returncode,
            stderr,
            "pacman's sync databases are missing, so packages can't be checked. Run `pacman -Sy` first "
            "(bootstrap.sh does it on the ISO).",
        )


# ----------------------
# Warnings
# ----------------------


class KeystoneWarning(UserWarning):
    """
    Base of every keystone warning: a valid config that may not do what the user expects, or a check that was
    skipped. The CLI shows them as warning panels; they never stop a command.
    """


class UnableToHibernate(KeystoneWarning):
    """
    Standard layout with encryption and swap: the system can't hibernate
    (https://github.com/jcorgue/keystone/issues/97).
    """

    def __init__(self) -> None:
        msg = (
            "Hibernation won't work: with the standard layout, encrypted swap is a separate container "
            "the initramfs doesn't unlock on resume. Use the LVM layout to hibernate."
        )
        super().__init__(msg)


class IgnoredDriverPackages(KeystoneWarning):
    """
    Driver packages listed while the drivers mode isn't `manual`: they are not installed.
    """

    def __init__(self, mode: str, packages: list[str]) -> None:
        self.mode = mode
        self.packages = packages
        super().__init__(
            f"packages.video_drivers.packages ({', '.join(packages)}) won't be installed: they are only used when "
            f"packages.video_drivers.mode is 'manual', and it is '{mode}'. Set the mode to 'manual' to install them."
        )


class IgnoredRootSSHKey(KeystoneWarning):
    """
    `security.ssh.ssh_root_key` set while root can't log in over SSH: the key is not installed.
    """

    def __init__(self) -> None:
        super().__init__(
            "security.ssh.ssh_root_key won't be installed: root can't log in over SSH while "
            "security.ssh.permit_root_login is 'no'. Set it to 'prohibit-password' to let root in with this key."
        )


class UnstableDiskName(KeystoneWarning):
    """
    `storage.disk` given as anything but a `/dev/disk/by-id` or `/dev/disk/by-path` link, e.g. a kernel name like
    `/dev/sda`, which can name another disk the next time the config is installed. Carries the stable link of the same
    disk to use instead: without one there is nothing to warn about (ADR-0012).
    """

    def __init__(self, disk: str, stable_path: str) -> None:
        self.disk = disk
        self.stable_path = stable_path
        msg = (
            f"storage.disk '{disk}' can name another disk after a reboot or once another disk is plugged in, and a "
            "later install from this config would wipe that one."
            f" Use '{stable_path}' instead: the same disk, under a name that doesn't change."
        )
        super().__init__(msg)


class CheckSkipped(KeystoneWarning):
    """
    A check this machine couldn't run (a `ProbeFailed`), skipped by `validate` instead of failing.
    """

    def __init__(self, error: ProbeFailed) -> None:
        self.error = error
        super().__init__(f"Not checked: {error.msg}")
