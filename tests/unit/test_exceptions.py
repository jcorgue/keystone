"""
Suite of tests for the exception classes and exit codes in `exceptions`.
"""

import pytest

from keystone import exceptions
from keystone.exceptions import (
    CommandFailed,
    ConfigFileNotFound,
    IncompatibleKeystoneVersion,
    InstallationFailed,
    InvalidYAMLConfigFile,
    KeystoneException,
    MutuallyExclusiveOpts,
    NotArchISOEnvironment,
    ProbeFailed,
    ProbeToolMissing,
    UnreadableConfigFile,
    UnsupportedSchemaVersion,
    VolumeGroupsUnreadable,
)

_ALL_EXCEPTIONS = [
    ConfigFileNotFound,
    UnreadableConfigFile,
    InvalidYAMLConfigFile,
    InstallationFailed,
    NotArchISOEnvironment,
    MutuallyExclusiveOpts,
    UnsupportedSchemaVersion,
    IncompatibleKeystoneVersion,
]

_PROBE_EXCEPTIONS = [ProbeFailed, ProbeToolMissing, VolumeGroupsUnreadable]
"""Built from the failed command's data, not from a message."""

# ----------------------
# Tests
# ----------------------


@pytest.mark.parametrize(
    "exception, exit_code",
    [
        (ConfigFileNotFound, 10),
        (UnreadableConfigFile, 11),
        (InvalidYAMLConfigFile, 12),
        (InstallationFailed, 20),
        (NotArchISOEnvironment, 21),
        (MutuallyExclusiveOpts, 22),
        (UnsupportedSchemaVersion, 40),
        (IncompatibleKeystoneVersion, 41),
        (ProbeFailed, 100),
        (ProbeToolMissing, 101),
        (VolumeGroupsUnreadable, 102),
    ],
)
def test_exit_codes(exception, exit_code):
    """
    Test that every exception keeps its documented exit code.
    """
    assert exception.exit_code == exit_code


def test_exit_codes_are_unique():
    """
    Test that no two exceptions share an exit code, nor collide with the generic ones.
    """
    codes = [e.exit_code for e in _ALL_EXCEPTIONS + _PROBE_EXCEPTIONS]
    generic = {exceptions.ERROR_UNEXPECTED, exceptions.ERROR_VALIDATION_ERROR, exceptions.ERROR_KEYBOARD_INTERRUPTED}

    assert len(codes) == len(set(codes))
    assert not set(codes) & generic


def test_generic_exit_codes():
    """
    Test the exit codes for unexpected errors (EX_SOFTWARE), validation errors and Ctrl-C (128 + SIGINT).
    """
    assert exceptions.ERROR_UNEXPECTED == 70
    assert exceptions.ERROR_VALIDATION_ERROR == 30
    assert exceptions.ERROR_KEYBOARD_INTERRUPTED == 130


@pytest.mark.parametrize("exception", _ALL_EXCEPTIONS + _PROBE_EXCEPTIONS)
def test_exceptions_are_keystone_exceptions(exception):
    """
    Test that every exception can be caught as a `KeystoneException`.
    """
    assert issubclass(exception, KeystoneException)


@pytest.mark.parametrize("exception", _ALL_EXCEPTIONS)
def test_message_is_prefixed_with_class_name(exception):
    """
    Test that the message names the exception, both in `msg` and in `str()`.
    """
    error = exception("something went wrong")

    assert error.msg == f"{exception.__name__}: something went wrong"
    assert str(error) == error.msg


@pytest.mark.parametrize("exception", [ProbeToolMissing, VolumeGroupsUnreadable])
def test_probe_exceptions_are_probe_failures(exception):
    """
    Test that every probe failure can be caught as a `ProbeFailed`.
    """
    assert issubclass(exception, ProbeFailed)


def test_probe_failed_is_a_command_failure():
    """
    Test that a probe failure can be caught as any failed command.
    """
    assert issubclass(ProbeFailed, CommandFailed)


def test_command_failed_has_no_exit_code_of_its_own():
    """
    Test that the base of failed commands, never raised itself, keeps the default exit code instead of taking one
    from a range.
    """
    assert CommandFailed.exit_code == KeystoneException.exit_code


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
    Test that the error keeps what `pvs` printed and shows it, stripped, after saying how to fix it.
    """
    error = VolumeGroupsUnreadable(["pvs", "--noheadings"], 5, "  Permission denied\n")

    assert (error.command, error.returncode) == (["pvs", "--noheadings"], 5)
    assert error.stderr == "  Permission denied\n"
    assert "Run keystone as root" in error.msg
    assert error.msg.endswith("`pvs --noheadings` said: Permission denied")


def test_repr():
    """
    Test the representation used when debugging.
    """
    error = ConfigFileNotFound("missing")
    assert repr(error) == "[ConfigFileNotFound] ConfigFileNotFound: missing"


def test_base_exception_default_exit_code():
    """
    Test that an exception without its own exit code falls back to 99.
    """
    assert KeystoneException("x").exit_code == 99
