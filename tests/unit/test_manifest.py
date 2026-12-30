"""
Suite of tests for the repo manifest: the `RepoManifest` model and `check_manifest`.
"""

from collections.abc import Callable

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version
from pydantic import ValidationError

from keystone import contract
from keystone.contract import CONFIG_SCHEMA_VERSION, RepoManifest, check_manifest
from keystone.exceptions import IncompatibleKeystoneVersion, UnsupportedSchemaVersion
from tests.fixtures import validation_errors

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def installed_version(monkeypatch) -> Callable[[str], None]:
    """
    Set the keystone version `check_manifest` sees, so tests don't depend on the real one.
    """

    def _set(version: str) -> None:
        monkeypatch.setattr(contract, "__version__", version)

    _set("0.3.0")
    return _set


@pytest.fixture
def unsupported_schemas(monkeypatch) -> None:
    """
    Pretend this keystone reads schemas 2 and 3, so schemas below and above the supported range can be tested.
    """
    monkeypatch.setattr(contract, "_SUPPORTED_SCHEMA_VERSIONS", frozenset({2, 3}))


def _manifest(keystone: str = ">=0.3,<0.4", schema_version: int = CONFIG_SCHEMA_VERSION) -> RepoManifest:
    """
    Build a valid manifest, overriding only what a test cares about.
    """
    return RepoManifest(schema_version=schema_version, keystone=keystone)


# ----------------------
# Tests - RepoManifest
# ----------------------


@pytest.mark.parametrize(
    "specifier",
    [
        ">=0.3",
        ">=0.3,<0.4",
        "==0.3.2",
        "~=0.3",
        "!=0.3.1,>=0.3",
        "<1",
        ">=0.3,,<0.4",  # `packaging` ignores empty items between commas
    ],
)
def test_manifest_valid_specifiers(specifier):
    """
    Test that any PEP 440 specifier is accepted and kept as written, including an exact version.
    """
    assert _manifest(keystone=specifier).keystone == specifier


@pytest.mark.parametrize(
    "specifier",
    [
        "0.3",
        "latest",
        "=>0.3",
        ">= 0.3 <0.4",
        "",  # `packaging` accepts it as "any version", which would make the requirement useless
        "   ",
        ",",
    ],
)
def test_manifest_invalid_specifiers(specifier):
    """
    Test that a value that isn't a non-empty PEP 440 specifier is rejected, with an example of the expected format.
    """
    with pytest.raises(ValidationError) as exc_info:
        _manifest(keystone=specifier)

    assert validation_errors(exc_info.value) == [(("keystone",), "invalid_version_specifier", {"value": specifier})]
    assert "'>=0.3,<0.4'" in str(exc_info.value)


@pytest.mark.parametrize("missing", ["schema_version", "keystone"])
def test_manifest_required_fields(missing):
    """
    Test that both fields are required: a manifest without a keystone requirement protects from nothing.
    """
    data = {"schema_version": CONFIG_SCHEMA_VERSION, "keystone": ">=0.3"}
    del data[missing]

    with pytest.raises(ValidationError) as exc_info:
        RepoManifest.model_validate(data)

    assert exc_info.value.errors()[0]["loc"] == (missing,)


@pytest.mark.parametrize("key", ["schema_versoin", "disks"])
def test_manifest_rejects_unknown_keys(key):
    """
    Test that a typo or a key from another file fails instead of being ignored.
    """
    data = {"schema_version": CONFIG_SCHEMA_VERSION, "keystone": ">=0.3", key: 1}

    with pytest.raises(ValidationError) as exc_info:
        RepoManifest.model_validate(data)

    assert [(loc, error_type) for loc, error_type, _ in validation_errors(exc_info.value)] == [
        (
            (key,),
            "extra_forbidden",
        )
    ]


@pytest.mark.parametrize("value", ["one", 1.5, None])
def test_manifest_schema_version_must_be_an_integer(value):
    """
    Test that the schema version is an integer.
    """
    with pytest.raises(ValidationError) as exc_info:
        RepoManifest.model_validate({"schema_version": value, "keystone": ">=0.3"})

    assert exc_info.value.errors()[0]["loc"] == ("schema_version",)


def test_manifest_accepts_unsupported_schema():
    """
    Test that the model only validates the format: whether the schema is supported is up to `check_manifest`.
    """
    assert _manifest(schema_version=99).schema_version == 99


# ----------------------
# Tests - check_manifest
# ----------------------


@pytest.mark.parametrize("specifier", [">=0.3,<0.4", ">=0.3", "==0.3.0", "~=0.3", "<1"])
def test_check_manifest_compatible(installed_version, specifier):
    """
    Test that a manifest whose requirements this keystone meets passes.
    """
    check_manifest(_manifest(keystone=specifier))


@pytest.mark.parametrize(
    "specifier",
    [
        ">=0.4",  # Installed keystone is older than required
        "<0.3",  # Installed keystone is newer than allowed
        ">=0.2,<0.3",
        "==0.3.1",
    ],
)
def test_check_manifest_incompatible_keystone(installed_version, specifier):
    """
    Test that a keystone version outside the requirement is refused, saying what the repo wants and what is installed.
    """
    with pytest.raises(IncompatibleKeystoneVersion) as exc_info:
        check_manifest(_manifest(keystone=specifier))

    assert (exc_info.value.required, exc_info.value.installed) == (SpecifierSet(specifier), Version("0.3.0"))


def test_check_manifest_prerelease_excluded(installed_version):
    """
    Test that a pre-release doesn't meet a requirement for the final version, as PEP 440 specifies.
    """
    installed_version("0.4.0rc1")

    with pytest.raises(IncompatibleKeystoneVersion):
        check_manifest(_manifest(keystone=">=0.4"))


@pytest.mark.parametrize(
    "schema, hint",
    [
        (4, "update keystone"),  # Newer than any supported schema
        (1, "migrate the repo to a supported schema"),  # Older than any supported schema
    ],
)
def test_check_manifest_unsupported_schema(installed_version, unsupported_schemas, schema, hint):
    """
    Test that an unsupported schema is refused, with advice that depends on whether it is newer or older.
    """
    with pytest.raises(UnsupportedSchemaVersion) as exc_info:
        check_manifest(_manifest(schema_version=schema))

    assert (exc_info.value.found, exc_info.value.supported, exc_info.value.installed) == (schema, [2, 3], "0.3.0")
    assert exc_info.value.msg.endswith(hint)


def test_check_manifest_keystone_checked_first(installed_version):
    """
    Test that, when both requirements fail, the keystone version is reported: updating keystone is the useful advice.
    """
    with pytest.raises(IncompatibleKeystoneVersion):
        check_manifest(_manifest(keystone=">=0.4", schema_version=99))


def test_check_manifest_current_schema_supported(installed_version):
    """
    Test that the schema this keystone writes is one it reads.
    """
    check_manifest(_manifest(schema_version=CONFIG_SCHEMA_VERSION))
