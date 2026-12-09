"""
Suite of integration tests for an encrypted install (LVM on LUKS), unlocked at boot by typing the passphrase.
"""

import re
import subprocess
import time
from collections.abc import Iterator

import pytest

from tests.integration.conftest import VmFactory
from tests.integration.sandbox import (
    HOST,
    LIVE_REPO,
    LUKS_PASSPHRASE,
    PASSWORD,
    USER,
    Firmware,
    Sandbox,
    bootstrap,
    commit,
    enable_ssh,
    init_repo,
    install,
    replace_in_file,
)

pytestmark = pytest.mark.integration

_UNLOCK_TIMEOUT = 300
_RETYPE_INTERVAL = 10

_GRUB_STARTED = re.compile(r'starting Boot[0-9A-F]{4} "GRUB"')
"""What the UEFI firmware logs on the serial console as it hands over to GRUB, which logs nothing there itself."""

_GRUB_MENU_MARGIN = 15
"""Seconds to let GRUB's menu time out (5 s, Arch's default) before typing: in the menu, letters are commands."""

# ----------------------
# Fixtures
# ----------------------


def _unlock(vm: Sandbox) -> None:
    """
    Type the passphrase at the boot prompt until SSH answers.

    Nothing is typed until GRUB's menu has timed out, since letters are commands there. The prompt itself has no
    output to wait for, so the passphrase is typed again until the system is up; extra keys land in the console
    login, harmlessly.
    """
    deadline = time.monotonic() + _UNLOCK_TIMEOUT
    while not _GRUB_STARTED.search(vm.serial_log.read_text(errors="replace")):
        if time.monotonic() > deadline:
            raise AssertionError(f"The firmware didn't start GRUB within {_UNLOCK_TIMEOUT}s")
        time.sleep(1)
    time.sleep(_GRUB_MENU_MARGIN)

    while True:
        vm.type_text(f"{LUKS_PASSPHRASE}\n")
        try:
            if vm.ssh("true", timeout=_RETYPE_INTERVAL).returncode == 0:
                return
        except subprocess.TimeoutExpired:
            pass
        if time.monotonic() > deadline:
            raise AssertionError(f"SSH didn't answer within {_UNLOCK_TIMEOUT}s of typing the passphrase")
        time.sleep(_RETYPE_INTERVAL)


@pytest.fixture(scope="module")
def encrypted(make_vm: VmFactory) -> Iterator[Sandbox]:
    """
    Install with encryption on and the passphrase exported, then boot from disk and unlock it.
    """
    with make_vm("encryption") as vm:
        vm.start("cd", Firmware.UEFI)
        bootstrap(vm)
        result = init_repo(vm)
        assert result.returncode == 0, result.stdout + result.stderr
        enable_ssh(vm)
        # The only `enabled` key in install.yml
        replace_in_file(vm, f"{LIVE_REPO}/hosts/{HOST}/install.yml", "    enabled: false", "    enabled: true")
        commit(vm, "Enable SSH and encryption")

        result = install(vm, env={"KEYSTONE_LUKS_PASSPHRASE": LUKS_PASSPHRASE})
        assert result.returncode == 0, result.stdout + result.stderr

        vm.shutdown()
        vm.sudo_password = PASSWORD
        vm.start("disk", Firmware.UEFI, user=USER, wait=False)
        _unlock(vm)
        yield vm


# ----------------------
# Tests
# ----------------------


def test_system_is_running(encrypted: Sandbox):
    """
    Test that the encrypted system, once unlocked with the passphrase, boots with every systemd unit started.

    On failure, the message lists the failed units.
    """
    state = encrypted.ssh("systemctl is-system-running --wait").stdout.strip()

    assert state == "running", encrypted.run("systemctl --failed --no-legend")


def test_root_is_on_luks(encrypted: Sandbox):
    """
    Test that `/` sits on a LUKS container: its device's chain down to the disk includes a `crypt` device.
    """
    root = encrypted.run("findmnt --noheadings --output SOURCE /").strip()

    # The device and everything under it, up to the disk: LV, then the LUKS container, then the partition
    assert "crypt" in encrypted.run(f"lsblk --inverse --noheadings --output TYPE {root}").split()


def test_home_is_on_luks(encrypted: Sandbox):
    """
    Test that `/home` sits on a LUKS container too: with LVM on LUKS, every logical volume is encrypted.
    """
    home = encrypted.run("findmnt --noheadings --output SOURCE /home").strip()

    assert "crypt" in encrypted.run(f"lsblk --inverse --noheadings --output TYPE {home}").split()
