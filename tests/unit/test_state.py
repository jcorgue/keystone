"""
Suite of tests for the state file's models in `state`.
"""

from pathlib import Path

from keystone.state import AuthorizedKey, Managed

# ----------------------------------------------------------------------
# Managed
# ----------------------------------------------------------------------


def test_managed_sorts_and_deduplicates():
    managed = Managed(
        packages=["zsh", "git", "zsh"],
        services=["sshd", "gdm"],
        authorized_keys=[
            AuthorizedKey(user="tester", key="ssh-ed25519 B"),
            AuthorizedKey(user="root", key="ssh-ed25519 A"),
            AuthorizedKey(user="tester", key="ssh-ed25519 B"),
        ],
        files=[Path("/etc/b"), Path("/etc/a"), Path("/etc/b")],
    )

    assert managed.packages == ["git", "zsh"]
    assert managed.services == ["gdm", "sshd"]
    assert managed.authorized_keys == [
        AuthorizedKey(user="root", key="ssh-ed25519 A"),
        AuthorizedKey(user="tester", key="ssh-ed25519 B"),
    ]
    assert managed.files == [Path("/etc/a"), Path("/etc/b")]


def test_managed_equal_whatever_the_order():
    keys = [AuthorizedKey(user="root", key="ssh-ed25519 A"), AuthorizedKey(user="tester", key="ssh-ed25519 B")]
    first = Managed(packages=["git", "zsh"], services=["gdm", "sshd"], authorized_keys=keys, files=[])
    second = Managed(packages=["zsh", "git"], services=["sshd", "gdm"], authorized_keys=keys[::-1], files=[])

    assert first == second
    assert first.model_dump_json() == second.model_dump_json()


def test_managed_read_back_from_json():
    managed = Managed(packages=["git"], services=[], authorized_keys=[], files=[Path("/etc/a")])

    assert Managed.model_validate_json(managed.model_dump_json()) == managed
