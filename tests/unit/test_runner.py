"""
Suite of tests for `runner.run_install`, the wrapper around ansible-runner.
"""

import json
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import ansible_runner
import pytest

from keystone import runner
from tests.fixtures import LUKS_ENV_VAR, LUKS_PASSPHRASE, PASSWORD_HASH, WIFI_ENV_VAR

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def fake_plan() -> SimpleNamespace:
    """
    Stand-in for a `Plan` with variables, secrets and the env vars they came from.
    """
    return SimpleNamespace(
        ansible_vars={"network": {"hostname": "box"}},
        secrets={"user_password": PASSWORD_HASH, "luks_passphrase": LUKS_PASSPHRASE},
        secret_env_vars=[WIFI_ENV_VAR, LUKS_ENV_VAR],
    )


@pytest.fixture
def private_data_dir(monkeypatch, tmp_path) -> Path:
    """
    Point the private data dir to a path inside a temporary directory, not created yet.
    """
    path = tmp_path / "private-data-dir"
    monkeypatch.setattr(runner, "_PRIVATE_DATA_DIR", path)
    return path


@pytest.fixture
def fake_run(monkeypatch, private_data_dir):
    """
    Replace `ansible_runner.run` with a fake that records its kwargs and what the secrets file held during the run.
    """
    state = SimpleNamespace(kwargs=None, secrets_file=None, result=MagicMock(spec=ansible_runner.runner.Runner))

    def _run(**kwargs):
        state.kwargs = kwargs
        path = Path(kwargs["extravars"]["keystone_secrets_path"])
        state.secrets_file = SimpleNamespace(
            path=path,
            mode=stat.S_IMODE(path.stat().st_mode),
            content=json.loads(path.read_text()),
        )
        state.private_dir_existed = private_data_dir.is_dir()
        state.playbook_existed = (Path(kwargs["project_dir"]) / kwargs["playbook"]).is_file()
        return state.result

    monkeypatch.setattr("keystone.runner.ansible_runner.run", _run)
    return state


# ----------------------
# Tests - ansible-runner arguments
# ----------------------


def test_run_install_returns_runner(fake_run, fake_plan):
    """
    Test that `run_install` returns the `Runner` ansible-runner produced.
    """
    assert runner.run_install(fake_plan) is fake_run.result


def test_run_install_playbook_paths(fake_run, fake_plan):
    """
    Test that the bundled playbook, roles and inventory are passed, the inventory as an absolute path.
    """
    runner.run_install(fake_plan)
    kwargs = fake_run.kwargs
    project_dir = Path(kwargs["project_dir"])

    assert kwargs["playbook"] == "site.yml"
    assert fake_run.playbook_existed is True  # The bundled content may only exist for the duration of the run
    assert Path(kwargs["roles_path"]) == project_dir / "roles"
    assert Path(kwargs["inventory"]).is_absolute()
    assert Path(kwargs["inventory"]) == project_dir / "inventory.yml"


def test_run_install_private_data_dir(fake_run, fake_plan, private_data_dir):
    """
    Test that the stable private data dir is created with mode 0700 before ansible-runner needs it.
    """
    runner.run_install(fake_plan)

    assert fake_run.kwargs["private_data_dir"] == private_data_dir
    assert fake_run.private_dir_existed is True
    assert stat.S_IMODE(private_data_dir.stat().st_mode) == 0o700


def test_run_install_existing_private_data_dir(fake_run, fake_plan, private_data_dir):
    """
    Test that an existing private data dir from a previous run is reused.
    """
    private_data_dir.mkdir(mode=0o700)
    runner.run_install(fake_plan)
    assert fake_run.private_dir_existed is True


def test_run_install_artifacts_and_env_files(fake_run, fake_plan):
    """
    Test that artifacts are rotated and ansible-runner never writes extravars or envvars into `env/`.
    """
    runner.run_install(fake_plan)

    assert fake_run.kwargs["rotate_artifacts"] == 3
    assert fake_run.kwargs["suppress_env_files"] is True


@pytest.mark.parametrize("quiet", [True, False])
@pytest.mark.parametrize("skip_tags", [None, ["setup_disks", "base_system"]])
def test_run_install_passes_options(fake_run, fake_plan, quiet, skip_tags):
    """
    Test that the output and skipped-tags options reach ansible-runner unchanged.
    """
    handler = MagicMock()
    runner.run_install(fake_plan, quiet=quiet, skip_tags=skip_tags, event_handler=handler)

    assert fake_run.kwargs["quiet"] is quiet
    assert fake_run.kwargs["skip_tags"] == skip_tags
    assert fake_run.kwargs["event_handler"] is handler


def test_run_install_defaults(fake_run, fake_plan):
    """
    Test the defaults: quiet output, no skipped tags, no event handler and no forced wipe.
    """
    runner.run_install(fake_plan)

    assert fake_run.kwargs["quiet"] is True
    assert fake_run.kwargs["skip_tags"] is None
    assert fake_run.kwargs["event_handler"] is None
    assert fake_run.kwargs["extravars"]["keystone_force_wipe"] is False


@pytest.mark.parametrize("force_wipe", [True, False])
def test_run_install_extravars(fake_run, fake_plan, force_wipe):
    """
    Test that extravars carry the plan under `keystone`, the wipe flag and only the path to the secrets.
    """
    runner.run_install(fake_plan, force_wipe=force_wipe)
    extravars = fake_run.kwargs["extravars"]

    assert set(extravars) == {"keystone", "keystone_force_wipe", "keystone_secrets_path"}
    assert extravars["keystone"] is fake_plan.ansible_vars
    assert extravars["keystone_force_wipe"] is force_wipe


# ----------------------
# Tests - secrets
# ----------------------


def test_secrets_not_in_extravars(fake_run, fake_plan):
    """
    Test that no secret value reaches extravars, which ansible-runner puts on the command line.
    """
    runner.run_install(fake_plan)
    dumped = json.dumps(fake_run.kwargs["extravars"])

    for value in fake_plan.secrets.values():
        assert value not in dumped


def test_secrets_file_during_run(fake_run, fake_plan):
    """
    Test that during the run the secrets file exists, is readable only by its owner and holds the plan's secrets.
    """
    runner.run_install(fake_plan)

    assert fake_run.secrets_file.mode == 0o600
    assert fake_run.secrets_file.content == fake_plan.secrets


def test_secrets_file_outside_private_data_dir(fake_run, fake_plan, private_data_dir):
    """
    Test that the secrets file isn't stored with the persistent ansible-runner artifacts.
    """
    runner.run_install(fake_plan)
    assert not fake_run.secrets_file.path.is_relative_to(private_data_dir)


def test_secrets_file_removed_after_run(fake_run, fake_plan):
    """
    Test that the secrets file is deleted once the run ends.
    """
    runner.run_install(fake_plan)
    assert not fake_run.secrets_file.path.exists()


def test_secrets_file_removed_when_run_fails(monkeypatch, private_data_dir, fake_plan):
    """
    Test that the secrets file is deleted even when ansible-runner raises.
    """
    seen = {}

    def _run(**kwargs):
        seen["path"] = Path(kwargs["extravars"]["keystone_secrets_path"])
        raise RuntimeError("ansible-runner crashed")

    monkeypatch.setattr("keystone.runner.ansible_runner.run", _run)

    with pytest.raises(RuntimeError, match="ansible-runner crashed"):
        runner.run_install(fake_plan)
    assert not seen["path"].exists()


def test_secret_env_vars_blanked(fake_run, fake_plan):
    """
    Test that the env vars secrets came from are blanked for the child, so artifacts don't record them.
    """
    runner.run_install(fake_plan)
    assert fake_run.kwargs["envvars"] == {WIFI_ENV_VAR: "", LUKS_ENV_VAR: ""}


def test_no_secret_env_vars(fake_run, fake_plan):
    """
    Test that a plan without secret env vars blanks nothing.
    """
    fake_plan.secret_env_vars = []
    runner.run_install(fake_plan)
    assert fake_run.kwargs["envvars"] == {}


# ----------------------
# Tests - result type
# ----------------------


def test_run_install_rejects_non_runner(fake_run, fake_plan):
    """
    Test that anything other than a `Runner` (only possible with `streamer=`) raises a TypeError.
    """
    fake_run.result = object()

    with pytest.raises(TypeError, match="returned object, expected Runner"):
        runner.run_install(fake_plan)
