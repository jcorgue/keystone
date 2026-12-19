"""
Suite of tests for the Arch package recipe (`PKGBUILD`, ADR-0010): it must stay in step with the Python package and the
Ansible collections the other environments install (`requirements.yml`).
"""

import re
import tomllib

import yaml

from tests.fixtures import REPO_ROOT

_PKGBUILD = (REPO_ROOT / "PKGBUILD").read_text()

# ----------------------
# Version
# ----------------------


def test_pkgbuild_version_matches_pyproject():
    """
    Test that the PKGBUILD's `pkgver` is the version in `pyproject.toml`, so the Arch package and the Python package
    it contains never carry different versions.
    """
    pkgver = re.search(r"^pkgver=(\S+)$", _PKGBUILD, re.MULTILINE)
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())

    assert pkgver is not None
    assert pkgver.group(1) == pyproject["project"]["version"]


# ----------------------
# Ansible collections
# ----------------------


def test_pkgbuild_collections_match_requirements():
    """
    Test that the collection tarballs the PKGBUILD downloads (`<namespace>-<name>-<version>.tar.gz`) are the
    collections and exact versions of `requirements.yml`, so the package runs the collections CI and the ISO use.
    """
    tarballs = re.findall(r"/([a-z0-9_]+)-([a-z0-9_]+)-([0-9.]+)\.tar\.gz", _PKGBUILD)
    requirements = yaml.safe_load((REPO_ROOT / "requirements.yml").read_text())["collections"]

    assert tarballs
    assert {f"{namespace}.{name}": f"=={version}" for namespace, name, version in tarballs} == {
        collection["name"]: collection["version"] for collection in requirements
    }
