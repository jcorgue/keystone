"""
Suite of tests for the exception classes and exit codes in `exceptions`.
"""

from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from keystone import exceptions, loader
from keystone.exceptions import (
    CloneToRemoteRepo,
    CommandFailed,
    ConfigFileNotFound,
    ConfigFileNotMapping,
    ConfigOutsideHosts,
    ConflictingValues,
    DuplicateKey,
    EmptyConfigFile,
    GitFailed,
    GitMissing,
    HostNotFound,
    ImportCycle,
    ImportOutsideHosts,
    IncompatibleKeystoneVersion,
    InstallationFailed,
    InstalledDiskUnidentified,
    InvalidConfig,
    InvalidImports,
    InvalidRepo,
    InvalidYAMLConfigFile,
    KeystoneException,
    KeystonePackageMissing,
    KeystonePackageVersionMismatch,
    MalformedYAMLConfigFile,
    ManifestAlreadyExists,
    MutuallyExclusiveOpts,
    NoDiskFound,
    NotArchISOEnvironment,
    PackageDatabasesMissing,
    ProbeFailed,
    ProbeToolMissing,
    RefNotFound,
    RepoFileMissing,
    RepoNotADirectory,
    RepoNotGitRoot,
    RepoNotWritten,
    RepoPathNotEmpty,
    RepoURLWithCredentials,
    RepoWithoutManifest,
    SSHRepoURL,
    StateFileError,
    StateMissing,
    StateNotWritten,
    StateTooNew,
    StateUnreadable,
    UncommittedChanges,
    UnreadableConfigFile,
    UnsupportedRepoURL,
    UnsupportedSchemaVersion,
    UnsupportedURLScheme,
    UnusableKeystonePackage,
    VolumeGroupsUnreadable,
)

_EXIT_CODES = {
    ConfigFileNotFound: 10,
    UnreadableConfigFile: 11,
    MalformedYAMLConfigFile: 12,
    EmptyConfigFile: 13,
    HostNotFound: 14,
    ConfigFileNotMapping: 15,
    InvalidImports: 16,
    ImportCycle: 17,
    NoDiskFound: 18,
    ImportOutsideHosts: 19,
    InstallationFailed: 20,
    NotArchISOEnvironment: 21,
    MutuallyExclusiveOpts: 22,
    CloneToRemoteRepo: 23,
    KeystonePackageMissing: 24,
    KeystonePackageVersionMismatch: 25,
    InstalledDiskUnidentified: 26,
    ConflictingValues: 27,
    ConfigOutsideHosts: 28,
    DuplicateKey: 29,
    InvalidConfig: 30,
    UnsupportedSchemaVersion: 40,
    IncompatibleKeystoneVersion: 41,
    RepoNotADirectory: 50,
    RepoWithoutManifest: 51,
    RepoNotGitRoot: 52,
    UncommittedChanges: 53,
    RefNotFound: 54,
    SSHRepoURL: 55,
    UnsupportedURLScheme: 56,
    RepoURLWithCredentials: 57,
    GitFailed: 58,
    GitMissing: 59,
    RepoFileMissing: 60,
    RepoPathNotEmpty: 61,
    ManifestAlreadyExists: 62,
    RepoNotWritten: 63,
    StateMissing: 80,
    StateTooNew: 81,
    StateUnreadable: 82,
    StateNotWritten: 83,
    ProbeFailed: 100,
    ProbeToolMissing: 101,
    VolumeGroupsUnreadable: 102,
    PackageDatabasesMissing: 103,
}
"""The documented exit code of every exception keystone raises."""


def _raised_exceptions() -> set[type[KeystoneException]]:
    """
    Return every exception `exceptions` defines that is raised: the subclasses of `KeystoneException`, at any depth,
    with an exit code of their own. The bases of a family have none.
    """
    found: set[type[KeystoneException]] = set()
    pending = [KeystoneException]
    while pending:
        for subclass in pending.pop().__subclasses__():
            pending.append(subclass)
            if subclass.__module__ == exceptions.__name__ and "exit_code" in vars(subclass):
                found.add(subclass)
    return found


# ----------------------
# Tests
# ----------------------


@pytest.mark.parametrize("exception, exit_code", _EXIT_CODES.items())
def test_exit_codes(exception, exit_code):
    """
    Test that every exception keeps its documented exit code.
    """
    assert exception.exit_code == exit_code


def test_every_exception_has_a_documented_exit_code():
    """
    Test that every exception keystone raises is in the exit code table, so a new one can't go untested.
    """
    assert _raised_exceptions() == set(_EXIT_CODES)


def test_exit_codes_are_unique():
    """
    Test that no two exceptions share an exit code, nor take the one for unexpected errors or Ctrl-C.
    """
    codes = list(_EXIT_CODES.values())
    generic = {exceptions.ERROR_UNEXPECTED, exceptions.ERROR_KEYBOARD_INTERRUPTED}

    assert len(codes) == len(set(codes))
    assert not set(codes) & generic


def test_generic_exit_codes():
    """
    Test the exit codes for unexpected errors (EX_SOFTWARE), validation errors and Ctrl-C (128 + SIGINT).
    """
    assert exceptions.ERROR_UNEXPECTED == 70
    assert exceptions.ERROR_VALIDATION_ERROR == 30
    assert exceptions.ERROR_KEYBOARD_INTERRUPTED == 130


@pytest.mark.parametrize(
    "error, message",
    [
        (KeystoneException("something went wrong"), "something went wrong"),
        (NoDiskFound(), "No disk found on this machine to install to"),
    ],
)
def test_message_is_prefixed_with_class_name(error, message):
    """
    Test that the message names the exception, both in `msg` and in `str()`, whether it is given or built.
    """
    assert error.msg == f"{type(error).__name__}: {message}"
    assert str(error) == error.msg


@pytest.mark.parametrize("exception", [ProbeToolMissing, VolumeGroupsUnreadable, PackageDatabasesMissing])
def test_probe_exceptions_are_probe_failures(exception):
    """
    Test that every probe failure can be caught as a `ProbeFailed`.
    """
    assert issubclass(exception, ProbeFailed)


@pytest.mark.parametrize(
    "base, exceptions",
    [
        (CommandFailed, [ProbeFailed, GitFailed]),
        (InvalidYAMLConfigFile, [MalformedYAMLConfigFile, EmptyConfigFile, ConfigFileNotMapping]),
        (InvalidRepo, [RepoNotADirectory, RepoWithoutManifest, RepoNotGitRoot, RepoFileMissing]),
        (UnsupportedRepoURL, [SSHRepoURL, UnsupportedURLScheme, RepoURLWithCredentials]),
        (UnusableKeystonePackage, [KeystonePackageMissing, KeystonePackageVersionMismatch]),
        (StateFileError, [StateMissing, StateTooNew, StateUnreadable, StateNotWritten]),
    ],
)
def test_families(base, exceptions):
    """
    Test that each exception of a family can be caught as the family.
    """
    assert all(issubclass(exception, base) for exception in exceptions)


@pytest.mark.parametrize(
    "base",
    [CommandFailed, InvalidYAMLConfigFile, InvalidRepo, UnsupportedRepoURL, UnusableKeystonePackage, StateFileError],
)
def test_family_bases_have_no_exit_code_of_their_own(base):
    """
    Test that the base of a family, never raised itself, keeps the default exit code instead of taking one from a
    range.
    """
    assert base.exit_code == KeystoneException.exit_code


def test_keystone_package_errors_carry_their_data():
    """
    Test that both package errors keep the package's path, the mismatch both versions, and that their messages name
    the path and send the user to bootstrap.sh, which builds the package.
    """
    path = Path("/tmp/keystone.pkg.tar.zst")
    missing = KeystonePackageMissing(path)
    mismatch = KeystonePackageVersionMismatch(path, "0.1.0", "0.2.0")

    assert (missing.path, mismatch.path) == (path, path)
    assert (mismatch.package_version, mismatch.running_version) == ("0.1.0", "0.2.0")
    for error in (missing, mismatch):
        assert str(path) in error.msg
        assert "bootstrap.sh" in error.msg
    assert "0.1.0" in mismatch.msg
    assert "0.2.0" in mismatch.msg


def test_probe_failed_carries_the_command():
    """
    Test that the error keeps the command, its exit code and its stderr, and shows the command line and the stripped
    stderr.
    """
    error = ProbeFailed(["lsblk", "--output", "PATH,TYPE"], 32, "lsblk: /dev/vdz: not a block device\n")

    assert (error.command, error.returncode) == (["lsblk", "--output", "PATH,TYPE"], 32)
    assert error.stderr == "lsblk: /dev/vdz: not a block device\n"
    assert "`lsblk --output PATH,TYPE`" in error.msg
    assert error.msg.endswith("lsblk: /dev/vdz: not a block device")


def test_probe_tool_missing_names_the_package():
    """
    Test that a missing command has no exit code nor stderr, and the error names the package that provides it.
    """
    error = ProbeToolMissing(["lspci", "-mm", "-nn"], "pciutils")

    assert (error.command, error.returncode, error.stderr) == (["lspci", "-mm", "-nn"], None, "")
    assert error.package == "pciutils"
    assert "`lspci`" in error.msg
    assert "`pciutils`" in error.msg


def test_volume_groups_unreadable_carries_stderr():
    """
    Test that the error keeps what `pvs` printed and shows it, stripped, with the command line.
    """
    error = VolumeGroupsUnreadable(["pvs", "--noheadings"], 5, "  Permission denied\n")

    assert (error.command, error.returncode) == (["pvs", "--noheadings"], 5)
    assert error.stderr == "  Permission denied\n"
    assert "`pvs --noheadings`" in error.msg
    assert error.msg.endswith("Permission denied")


def test_package_databases_missing_carries_pacman_failure():
    """
    Test that the error keeps pacman's command, exit code and stderr, and says how to download the databases.
    """
    error = PackageDatabasesMissing(["pacman", "-Sp", "--", "neovim"], 1, "error: target not found: neovim\n")

    assert (error.command, error.returncode) == (["pacman", "-Sp", "--", "neovim"], 1)
    assert error.stderr == "error: target not found: neovim\n"
    assert "`pacman -Sy`" in error.msg


@pytest.mark.parametrize("exception", [RepoNotADirectory, RepoWithoutManifest, RepoNotGitRoot])
def test_invalid_repo_carries_the_path(exception):
    """
    Test that every invalid repo keeps the path, and names it.
    """
    error = exception(Path("/srv/config"))

    assert error.path == Path("/srv/config")
    assert "'/srv/config'" in error.msg


def test_config_file_errors_carry_the_path():
    """
    Test that every error about a config file keeps its path and names it, with what went wrong.
    """
    path = Path("/srv/config/hosts/laptop/config.yml")
    errors = [
        ConfigFileNotFound(path),
        UnreadableConfigFile(path, "Permission denied"),
        MalformedYAMLConfigFile(path, "found character '\\t'"),
        EmptyConfigFile(path),
        ConfigFileNotMapping(path, "list"),
        DuplicateKey(path, "packages", (12, 118)),
    ]

    assert all(error.path == path and f"'{path}'" in error.msg for error in errors)
    assert errors[1].msg.endswith("Permission denied")
    assert errors[2].msg.endswith("found character '\\t'")
    assert errors[4].msg.endswith("found list")
    assert errors[5].msg.endswith("sets `packages` twice, in lines 12 and 118")


@pytest.mark.parametrize("available, listed", [(["alpha", "test"], "alpha, test"), ([], "none")])
def test_host_not_found_lists_the_hosts(available, listed):
    """
    Test that an unknown host keeps the hosts the repo has, and lists them.
    """
    error = HostNotFound("laptop", Path("/srv/config/hosts"), available)

    assert (error.host, error.hosts_dir, error.available) == ("laptop", Path("/srv/config/hosts"), available)
    assert error.msg.endswith(listed)


@pytest.mark.parametrize("found, hint", [(4, "update keystone"), (1, "migrate the repo to a supported schema")])
def test_unsupported_schema_version_advises(found, hint):
    """
    Test that an unsupported schema keeps the versions, sorted, and advises according to whether it is newer or older.
    """
    error = UnsupportedSchemaVersion(found, [3, 2], "0.3.0")

    assert (error.found, error.supported, error.installed) == (found, [2, 3], "0.3.0")
    assert "2, 3" in error.msg
    assert error.hint == hint
    assert error.msg.endswith(f": {hint}")


@pytest.mark.parametrize(
    "required, too_old",
    [
        (">=0.4", True),
        (">=0.4,<0.5", True),
        ("==0.4.*", True),
        ("~=0.4", True),
        ("!=0.3.0,>=0.4", True),  # Both conditions fail, and the order they are written in doesn't matter
        (">=0.4,!=0.3.0", True),
        ("<0.2", False),
        ("<0.3.0", False),  # The first version left out
        (">=0.1,<0.2", False),
        ("==0.2.*", False),
        ("===other", False),
    ],
)
def test_incompatible_keystone_version(required, too_old):
    """
    Test that an incompatible keystone keeps what the repo requires and what is installed, and advises to update
    keystone if it is too old, or the requirement, naming the manifest it is in, if it is too new.
    """
    error = IncompatibleKeystoneVersion(SpecifierSet(required), Version("0.3.0"))

    assert (error.required, error.installed) == (SpecifierSet(required), Version("0.3.0"))
    assert error.hint == (
        "update keystone" if too_old else f"update the 'keystone' requirement in {loader.MANIFEST_FILE}"
    )
    assert error.msg.endswith(f": {error.hint}")


def test_repo_file_missing_names_the_layout():
    """
    Test that a missing file of a host keeps the repo and the file, and states the layout with the names the loader
    reads, which this module can't import.
    """
    error = RepoFileMissing(Path("/srv/config"), "hosts/laptop/config.yml")

    assert (error.path, error.file) == (Path("/srv/config"), "hosts/laptop/config.yml")
    for name in (loader.MANIFEST_FILE, loader.HOSTS_DIR, loader.CONFIG_FILE):
        assert name in error.msg


def test_repo_without_manifest_names_the_manifest():
    """
    Test that a repo without a manifest names the manifest file the loader reads, which this module can't import.
    """
    assert loader.MANIFEST_FILE in RepoWithoutManifest(Path("/srv/config")).msg


def test_manifest_already_exists_carries_the_path():
    """
    Test that the error keeps the path of the manifest that is already there, and names it.
    """
    error = ManifestAlreadyExists(Path("/srv/config/keystone.yml"))

    assert error.path == Path("/srv/config/keystone.yml")
    assert "'/srv/config/keystone.yml'" in error.msg


def test_ref_not_found_carries_the_ref():
    """
    Test that the error keeps the ref and the repo, and names both.
    """
    error = RefNotFound("v9", "https://example.com/c.git")

    assert (error.ref, error.source) == ("v9", "https://example.com/c.git")
    assert "'v9'" in error.msg
    assert "'https://example.com/c.git'" in error.msg


def test_unsupported_url_scheme_names_the_scheme():
    """
    Test that an unsupported scheme is kept, and named.
    """
    error = UnsupportedURLScheme("http")

    assert error.scheme == "http"
    assert "http://" in error.msg


def test_git_failed_says_what_keystone_was_doing():
    """
    Test that a git failure keeps the command and what keystone was doing, and shows both with git's stripped stderr.
    """
    error = GitFailed(["git", "clone", "--", "https://example.com/c.git"], 128, "fatal: not found\n", "clone 'c'")

    assert (error.returncode, error.action) == (128, "clone 'c'")
    assert error.msg.endswith("clone 'c': fatal: not found")


def test_git_missing_names_the_package():
    """
    Test that a missing git has no exit code and says what it couldn't do and what to install.
    """
    error = GitMissing(["git", "clone"], "clone 'c'")

    assert (error.returncode, error.stderr, error.action) == (None, "", "clone 'c'")
    assert "clone 'c'" in error.msg
    assert "`git`" in error.msg


def test_installation_failed_carries_the_run():
    """
    Test that a failed install keeps ansible-runner's status and exit code, and shows both.
    """
    error = InstallationFailed("timeout", 254)

    assert (error.status, error.rc) == ("timeout", 254)
    assert "timeout" in error.msg
    assert "rc=254" in error.msg


def test_installation_failed_names_where_it_stopped():
    """
    Test that a failed install keeps the role and task it stopped in and the command that resumes it, and shows them.
    """
    command = ["keystone", "install", "--host", "h", "--from", "network", "/root/my config"]
    error = InstallationFailed("failed", 2, "network", "Ensure Wi-Fi", command)

    assert (error.failed_role, error.failed_task, error.resume_command) == ("network", "Ensure Wi-Fi", command)
    assert "'network'" in error.msg
    assert "'Ensure Wi-Fi'" in error.msg
    assert "keystone install --host h --from network '/root/my config'" in error.msg  # Quoted for a shell


def test_mutually_exclusive_opts_names_both():
    """
    Test that the error keeps both options, and names them.
    """
    error = MutuallyExclusiveOpts("--from", "--skip-role")

    assert error.options == ("--from", "--skip-role")
    assert "--from" in error.msg
    assert "--skip-role" in error.msg


def test_uncommitted_changes_lists_the_paths():
    """
    Test that uncommitted changes keep the repo and the paths, and list them.
    """
    error = UncommittedChanges(Path("/srv/config"), ["hosts/test/config.yml", "notes.txt"])

    assert (error.path, error.paths) == (Path("/srv/config"), ["hosts/test/config.yml", "notes.txt"])
    assert "'/srv/config'" in error.msg
    assert error.msg.endswith("hosts/test/config.yml, notes.txt")


def test_repo_path_not_empty_names_the_path():
    """
    Test that the error keeps the path init was given, and names it.
    """
    error = RepoPathNotEmpty(Path("/srv/config"))

    assert error.path == Path("/srv/config")
    assert "'/srv/config'" in error.msg


def test_repo_not_written_carries_the_reason():
    """
    Test that the error keeps the path and the system's reason, and names both.
    """
    error = RepoNotWritten(Path("/srv/config"), "Permission denied")

    assert (error.path, error.reason) == (Path("/srv/config"), "Permission denied")
    assert "'/srv/config'" in error.msg
    assert "Permission denied" in error.msg


def test_repr():
    """
    Test the representation used when debugging.
    """
    error = KeystoneException("missing")
    assert repr(error) == "[KeystoneException] KeystoneException: missing"


def test_base_exception_default_exit_code():
    """
    Test that an exception without its own exit code falls back to 99.
    """
    assert KeystoneException("x").exit_code == 99


def test_state_errors_carry_the_path():
    """
    Test that every state file error keeps the path, names it, and keeps why when it has a reason.
    """
    path = Path("/var/lib/keystone/state.json")
    unreadable = StateUnreadable(path, "Expecting value: line 1 column 1 (char 0)")
    not_written = StateNotWritten(path, "No space left on device")
    errors = [StateMissing(path), StateTooNew(path, found=3, supported=1, installed="0.1.0"), unreadable, not_written]

    assert all(error.path == path and f"'{path}'" in error.msg for error in errors)
    assert unreadable.reason == "Expecting value: line 1 column 1 (char 0)"
    assert not_written.reason == "No space left on device"


def test_state_missing_points_to_reinstalling():
    """
    Test that a missing state names the only way out in the first release.
    """
    assert "`keystone install`" in StateMissing(Path("/var/lib/keystone/state.json")).msg


def test_state_too_new_carries_the_versions():
    """
    Test that a state from a newer keystone keeps the version found, the newest supported and the installed keystone.
    """
    error = StateTooNew(Path("/var/lib/keystone/state.json"), found=3, supported=1, installed="0.1.0")

    assert (error.found, error.supported, error.installed) == (3, 1, "0.1.0")


def test_state_unreadable_points_to_the_backup():
    """
    Test that an unreadable state names the backup kept next to it.
    """
    assert "state.json.bak" in StateUnreadable(Path("/var/lib/keystone/state.json"), "bad").msg


def test_installed_disk_unidentified_carries_the_disk():
    """
    Test that an install without a disk identity keeps the disk and names it.
    """
    error = InstalledDiskUnidentified("/dev/disk/by-id/nvme-test")

    assert error.disk == "/dev/disk/by-id/nvme-test"
    assert "'/dev/disk/by-id/nvme-test'" in error.msg
