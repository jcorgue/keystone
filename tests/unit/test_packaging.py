"""
Suite of tests for the Arch package (ADR-0010): its recipe (`PKGBUILD`) must stay in step with the Python package and
the Ansible collections the other environments install (`requirements.yml`), and `bootstrap.sh` must keep it where
`keystone install` looks for it and know where `sandbox.sh` mounts the checkout.
"""

import re
import tomllib

import yaml

from keystone.probe import KEYSTONE_PACKAGE
from tests.fixtures import REPO_ROOT

_PKGBUILD = (REPO_ROOT / "PKGBUILD").read_text()

# ----------------------
# Helpers
# ----------------------

_REFERENCE = re.compile(r"\$\{(\w+)\}")
# `NAME=value` at the top level: a literal, quoted or not, with only `${VAR}` expansions in it
_ASSIGNMENT = re.compile(
    r'^(\w+)=(?:"([^"$]*(?:\$\{\w+\}[^"$]*)*)"|([^\s"\'$()]*(?:\$\{\w+\}[^\s"\'$()]*)*))$', re.MULTILINE
)


def _expand(text: str, variables: dict[str, str]) -> str:
    """
    Return `text` with each `${VAR}` replaced by its value in `variables`.
    """
    return _REFERENCE.sub(lambda m: variables[m.group(1)], text)


def _shell_variables(script: str) -> dict[str, str]:
    """
    Return the variables a shell script of the repo root assigns a literal at the top level (`NAME="value"` or
    `NAME=value`), with the `${VAR}` of the earlier ones expanded. One built from a variable without such a literal is
    left out.
    """
    variables: dict[str, str] = {}
    for name, quoted, unquoted in _ASSIGNMENT.findall((REPO_ROOT / script).read_text()):
        value = quoted or unquoted
        if all(reference in variables for reference in _REFERENCE.findall(value)):
            variables[name] = _expand(value, variables)
    return variables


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


def test_pkgbuild_poetry_version_matches_ci():
    """
    Test that the Poetry version the PKGBUILD exports `poetry.lock` with (`_poetry`) is the one every CI workflow
    installs (`POETRY_VERSION`), so the package is built from the lock with the Poetry that CI reads it with.
    """
    poetry = re.search(r"^_poetry=(\S+)$", _PKGBUILD, re.MULTILINE)
    workflows = {
        workflow.name: yaml.safe_load(workflow.read_text()).get("env", {}).get("POETRY_VERSION")
        for workflow in (REPO_ROOT / ".github" / "workflows").glob("*.yml")
    }
    ci_versions = {name: version for name, version in workflows.items() if version is not None}

    assert poetry is not None
    assert ci_versions
    assert ci_versions == dict.fromkeys(ci_versions, poetry.group(1))


# ----------------------
# Ansible collections
# ----------------------


def test_pkgbuild_collections_match_requirements():
    """
    Test that the collection tarballs the PKGBUILD downloads (`<namespace>-<name>-<version>.tar.gz`, its `source` with
    the variables expanded) are the collections and exact versions of `requirements.yml`, so the package runs the
    collections CI and the ISO use.
    """
    source = re.search(r"^source=\((.*?)\)$", _PKGBUILD, re.MULTILINE | re.DOTALL)
    assert source is not None
    urls = _expand(source.group(1), _shell_variables("PKGBUILD"))
    tarballs = re.findall(r"/([a-z0-9_]+)-([a-z0-9_]+)-([0-9.]+)\.tar\.gz", urls)
    requirements = yaml.safe_load((REPO_ROOT / "requirements.yml").read_text())["collections"]

    assert tarballs
    assert {f"{namespace}.{name}": f"=={version}" for namespace, name, version in tarballs} == {
        collection["name"]: collection["version"] for collection in requirements
    }


# ----------------------
# bootstrap.sh
# ----------------------


def test_bootstrap_package_path_matches_install():
    """
    Test that `bootstrap.sh` keeps the package where `keystone install` looks for it to install on the target.
    """
    assert _shell_variables("bootstrap.sh")["PACKAGE_FILE"] == str(KEYSTONE_PACKAGE)


def test_bootstrap_sandbox_source_matches_sandbox():
    """
    Test that the checkout path `bootstrap.sh` suggests in its errors is where `sandbox.sh` mounts it.
    """
    assert _shell_variables("bootstrap.sh")["SANDBOX_SOURCE"] == _shell_variables("sandbox.sh")["GUEST_SOURCE"]
