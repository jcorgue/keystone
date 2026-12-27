"""
Fixtures for the integration tests: virtual machines that are always stopped, with diagnostics saved on failure.
"""

import os
import shutil
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.fixtures import REPO_ROOT
from tests.fixtures.sandbox import KeystoneSandbox, Scenario, VmFactory, free_port

# ----------------------
# Checkout
# ----------------------


def _copy_checkout(source: Path, dest: Path) -> None:
    """
    Copy the files of a git checkout as they are now: uncommitted changes and untracked files are included, and the
    ones git ignores are left out.

    Args:
        source: Root of the checkout.
        dest: Directory to copy it to, created if missing.

    Raises:
        subprocess.CalledProcessError: If git can't list the files, e.g. `source` isn't a git repository.
    """
    # Split by null character to avoid git using quotes on special chars
    cmd = ["git", "-C", str(source), "ls-files", "--cached", "--others", "--exclude-standard", "-z"]
    result = subprocess.run(cmd, capture_output=True, check=True, text=True)

    # The output ends in a null byte, so the last element is empty
    for f in result.stdout.split("\x00")[:-1]:
        f = Path(f)

        # Ignore deleted files
        if not (source / f).is_file():
            continue

        # Create dir in dest and copy the file to it
        (dest / f.parent).mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / f, dest / f)


@pytest.fixture(scope="session")
def checkout(tmp_path_factory) -> Path:
    """
    The copy of the working tree every VM of this session installs, so changes to the
    tree during the run don't reach them.
    """
    tmp_checkout = tmp_path_factory.mktemp("keystone") / "checkout"
    _copy_checkout(REPO_ROOT, tmp_checkout)
    return tmp_checkout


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


@pytest.fixture(scope="session")
def make_vm(kvm_host, vms_dir, artifacts_dir, request, checkout) -> VmFactory:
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
        vm = KeystoneSandbox(directory=directory, checkout=checkout, ssh_port=free_port())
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
