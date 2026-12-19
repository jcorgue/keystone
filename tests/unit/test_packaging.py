"""
Suite of tests for the Arch package recipe (`PKGBUILD`, ADR-0010): it must stay in step with the Python package.
"""

import re
import tomllib

from tests.fixtures import REPO_ROOT

# ----------------------
# Version
# ----------------------


def test_pkgbuild_version_matches_pyproject():
    """
    Test that the PKGBUILD's `pkgver` is the version in `pyproject.toml`, so the Arch package and the Python package
    it contains never carry different versions.
    """
    pkgbuild = (REPO_ROOT / "PKGBUILD").read_text()
    pkgver = re.search(r"^pkgver=(\S+)$", pkgbuild, re.MULTILINE)
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())

    assert pkgver is not None
    assert pkgver.group(1) == pyproject["project"]["version"]
