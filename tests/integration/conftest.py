"""
Fixtures for the integration tests: virtual machines that are always stopped, with diagnostics saved on failure.
"""

import os
import shutil
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest

from tests.integration.sandbox import REPO_ROOT, KeystoneSandbox, Scenario, free_port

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

    @contextmanager
    def _make(name: str) -> Generator[KeystoneSandbox]:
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
