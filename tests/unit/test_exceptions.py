"""
Suite of tests for the exception classes and exit codes in `exceptions`.
"""

import pytest

from keystone import exceptions
from keystone.exceptions import (
    ConfigFileNotFound,
    IncompatibleKeystoneVersion,
    InstallationFailed,
    InvalidYAMLConfigFile,
    KeystoneException,
    MutuallyExclusiveOpts,
    NotArchISOEnvironment,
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

# ----------------------
# Tests
# ----------------------


@pytest.mark.parametrize(
    "exception, exit_code",
    [
        (ConfigFileNotFound, 10),
        (UnreadableConfigFile, 11),
        (InvalidYAMLConfigFile, 12),
        (VolumeGroupsUnreadable, 19),
        (InstallationFailed, 20),
        (NotArchISOEnvironment, 21),
        (MutuallyExclusiveOpts, 22),
        (UnsupportedSchemaVersion, 40),
        (IncompatibleKeystoneVersion, 41),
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
    codes = [e.exit_code for e in _ALL_EXCEPTIONS]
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


@pytest.mark.parametrize("exception", _ALL_EXCEPTIONS)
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


def test_volume_groups_unreadable_carries_stderr():
    """
    Test that the error keeps what `pvs` printed and shows it, stripped, after saying how to fix it.
    """
    error = VolumeGroupsUnreadable("  Permission denied\n")

    assert error.stderr == "  Permission denied\n"
    assert error.msg.endswith("(run keystone as root): Permission denied")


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
