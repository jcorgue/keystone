"""
Fixtures for the integration tests: virtual machines that are always stopped, with diagnostics saved on failure.
"""

import os
import shutil
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.integration.sandbox import REPO_ROOT, KeystoneSandbox, free_port

# ----------------------
# Requirements
# ----------------------


@pytest.fixture(scope="session")
def kvm_host() -> None:
    """
    Skip the integration tests on a host that can't run the VMs. `sandbox.sh` reports anything else it misses.
    """
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        pytest.skip("/dev/kvm is missing or not accessible: the VMs need KVM")
    if shutil.which("qemu-system-x86_64") is None:
        pytest.skip("qemu-system-x86_64 not found")


# ----------------------
# Scenario
# ----------------------


@dataclass(frozen=True)
class Scenario:
    """
    What a test configures in the system it installs: the answers it gives `keystone init`, and the LUKS passphrase.

    The tests pass these values to the VM's steps and check the installed system against them. Timezone and keymap
    aren't keystone's defaults, so the checks can tell they were applied.
    """

    host: str = "vm"
    """Name of the host in the config repo (`keystone init --host`)."""
    hostname: str = ""
    """Answer to `init`'s hostname question: empty takes the default, the host name."""
    user: str = "alice"
    """The user `init` creates, who logs in to the installed system."""
    password: str = "keystone-test"
    """The user's password, which `sudo` asks for: a throwaway VM's, not a secret."""
    timezone: str = "Europe/Madrid"
    keymap: str = "es"
    luks_passphrase: str = "keystoneluks2026"
    """Typed at boot with sendkey, which sends keys, not characters: the initramfs maps them with `keymap`, so it only
    uses keys that are the same in `us` and `es` (lowercase letters and digits)."""


@pytest.fixture(scope="session")
def scenario() -> Scenario:
    """
    The configuration every test installs. A module can override this fixture to install a different one.
    """
    return Scenario()


# ----------------------
# Virtual machines
# ----------------------


@pytest.fixture(scope="session")
def vms_dir() -> Path:
    """
    Where the VMs of this session live, emptied first: `$KEYSTONE_IT_DIR`, or `.test_environment/integration`.

    Not under pytest's temporary directory, which is often a tmpfs: an installed disk takes several GB of RAM there.
    """
    path = Path(os.environ.get("KEYSTONE_IT_DIR", REPO_ROOT / ".test_environment" / "integration"))
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True)
    return path


@pytest.fixture(scope="session")
def artifacts_dir(vms_dir) -> Path:
    """
    Where diagnostics of failed tests go: `$KEYSTONE_IT_ARTIFACTS` (CI uploads it), or `artifacts` in `vms_dir`.
    """
    path = Path(os.environ.get("KEYSTONE_IT_ARTIFACTS") or vms_dir / "artifacts")
    path.mkdir(parents=True, exist_ok=True)
    return path


type VmFactory = Callable[[str], AbstractContextManager[KeystoneSandbox]]


@pytest.fixture(scope="session")
def make_vm(kvm_host, vms_dir, artifacts_dir, request) -> VmFactory:
    """
    Factory of a context manager that yields a stopped VM in `vms_dir/<name>`, and stops it on exit.

    If anything failed while it was in use (the code inside the `with`, or a test that used it), its diagnostics are
    saved to `artifacts_dir/<name>` and its disk is kept, to boot it again with `SANDBOX_DIR=<its directory>
    ./sandbox.sh`. Otherwise the disk is deleted to free the space.
    """

    # TODO: Why `_make` returns an Iterator instead of a AbstactContextManager
    @contextmanager
    def _make(name: str) -> Iterator[KeystoneSandbox]:
        directory = vms_dir / name
        directory.mkdir()
        vm = KeystoneSandbox(directory=directory, ssh_port=free_port())
        failed_before = request.session.testsfailed
        failed = True
        try:
            yield vm
            failed = request.session.testsfailed > failed_before
        finally:
            try:
                if failed:
                    vm.collect_diagnostics(artifacts_dir / name)
            finally:
                vm.stop()
            if not failed:
                vm.disk.unlink(missing_ok=True)

    return _make
