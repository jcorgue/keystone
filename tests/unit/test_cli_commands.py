"""
Suite of tests for the CLI commands: the root app, `validate` and `install`.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock, call

import pytest
import typer
from click.testing import Result
from typer.testing import CliRunner

from keystone.__version__ import __version__
from keystone.cli import _version_callback, app
from keystone.contract import CONFIG_SCHEMA_VERSION, InstallSpec, SystemSpec
from keystone.exceptions import ConfigFileNotFound
from tests.fixtures import DISK, VALID_INSTALL_FILE, VALID_SYSTEM_FILE

# ----------------------
# Fixtures
# ----------------------


@pytest.fixture
def runner() -> CliRunner:
    """
    Typer CLI runner for invoking commands in tests.
    """
    return CliRunner()


@pytest.fixture
def spec_files(tmp_path) -> tuple[Path, Path]:
    """
    Existing `install.yml` and `system.yml` paths. Their content is irrelevant when `load_spec_file` is mocked.
    """
    paths = (tmp_path / "install.yml", tmp_path / "system.yml")
    for path in paths:
        path.write_text("{}\n")
    return paths


@pytest.fixture
def install_env(monkeypatch, make_install, make_system, install_data, system_data):
    """
    Mock everything `install` touches: the ISO and sentinel checks, config loading, the plan and the Ansible run.

    Defaults describe a first run on the ISO that succeeds. Tests tweak the returned namespace.
    """
    specs = {InstallSpec: make_install(install_data), SystemSpec: make_system(system_data)}
    env = SimpleNamespace(
        is_archiso=MagicMock(return_value=True),
        disk_setup_done=MagicMock(return_value=False),
        specs=specs,
        load_spec_file=MagicMock(side_effect=lambda path, model: specs[model]),
        plan=MagicMock(),
        run_install=MagicMock(return_value=SimpleNamespace(status="successful", rc=0)),
    )
    env.Plan = MagicMock(return_value=env.plan)

    monkeypatch.setattr("keystone.cli.install.is_archiso", env.is_archiso)
    monkeypatch.setattr("keystone.cli.install.disk_setup_done", env.disk_setup_done)
    monkeypatch.setattr("keystone.cli.install.load_spec_file", env.load_spec_file)
    monkeypatch.setattr("keystone.cli.install.Plan", env.Plan)
    monkeypatch.setattr("keystone.cli.install.run_install", env.run_install)
    return env


@pytest.fixture
def install(runner, spec_files, install_env):
    """
    Invoke `keystone install` with the given arguments and confirmation input.
    """
    install_file, system_file = spec_files

    def _install(*args: str, confirm: str | None = "y\n"):
        files = ["--install-file", str(install_file), "--system-file", str(system_file)]
        return runner.invoke(app, ["install", *files, *args], input=confirm)

    return _install


def _validate(runner: CliRunner, *args: str, install_file: Path = VALID_INSTALL_FILE) -> Result:
    """
    Invoke `keystone validate` on the valid test files, or on another `install.yml`.
    """
    files = ["--install-file", str(install_file), "--system-file", str(VALID_SYSTEM_FILE)]
    return runner.invoke(app, ["validate", *files, *args])


# ----------------------
# Tests - root app
# ----------------------


def test_version(runner):
    """
    Test that `--version` prints the program name, its version and the config schema it writes, and exits with 0.
    """
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.output == f"keystone v{__version__} (config schema {CONFIG_SCHEMA_VERSION})\n"


def test_version_callback_during_completion():
    """
    Test that the version callback does nothing while the shell completion parses the command line.
    """
    ctx = SimpleNamespace(resilient_parsing=True)
    assert _version_callback(True, cast(typer.Context, ctx)) is None


def test_no_args_shows_help(runner):
    """
    Test that running without a command shows the help.
    """
    result = runner.invoke(app, [])

    assert "Usage" in result.output
    assert "install" in result.output
    assert "validate" in result.output


@pytest.mark.parametrize("command", ["install", "validate"])
@pytest.mark.parametrize("option", ["--install-file", "--system-file"])
def test_missing_config_file_rejected_by_cli(runner, tmp_path, command, option):
    """
    Test that a config file that doesn't exist is rejected before the command runs.
    """
    result = runner.invoke(app, [command, option, str(tmp_path / "missing.yml")])

    assert result.exit_code == 2
    assert "does not exist" in result.output


# ----------------------
# Tests - validate
# ----------------------


def test_validate_valid_config(live_system, runner):
    """
    Test that valid files pass full validation and report success.
    """
    result = _validate(runner)

    assert result.exit_code == 0
    assert "are valid" in result.output
    assert "schema only" not in result.output
    live_system.disk_exists.assert_called_once()


def test_validate_schema_only(live_system, runner):
    """
    Test that `--schema-only` skips the live-system checks and says so.
    """
    live_system.disk_exists.return_value = False
    result = _validate(runner, "--schema-only")

    assert result.exit_code == 0
    assert "are valid - (schema only)" in result.output
    live_system.disk_exists.assert_not_called()


def test_validate_invalid_config(live_system, runner):
    """
    Test that an invalid config exits with 30 and lists the problems.
    """
    live_system.disk_exists.return_value = False
    result = _validate(runner)

    assert result.exit_code == 30
    assert "was not found on this machine" in result.stderr


def test_validate_unparseable_file(live_system, runner, tmp_path):
    """
    Test that a file that isn't valid YAML exits with its own code.
    """
    path = tmp_path / "install.yml"
    path.write_text("disks: [unclosed\n")
    result = _validate(runner, install_file=path)

    assert result.exit_code == 12
    assert "is not valid YAML" in result.stderr


# ----------------------
# Tests - install: preconditions
# ----------------------


def test_install_success(install, install_env):
    """
    Test a successful first run: the config is fully validated, planned and run, and the command exits with 0.
    """
    result = install()

    assert result.exit_code == 0
    install_env.Plan.assert_called_once_with(install_env.specs[InstallSpec], install_env.specs[SystemSpec])
    install_env.run_install.assert_called_once_with(install_env.plan, quiet=False, skip_tags=None, force_wipe=False)


def test_install_validates_fully(install, install_env, spec_files):
    """
    Test that install never uses schema-only validation: the live-system checks protect the disk.
    """
    install_file, system_file = spec_files
    install()

    assert install_env.load_spec_file.call_args_list == [call(install_file, InstallSpec), call(system_file, SystemSpec)]


def test_install_outside_iso(install, install_env):
    """
    Test that install refuses to run outside the Arch ISO, before loading the config.
    """
    install_env.is_archiso.return_value = False
    result = install()

    assert result.exit_code == 21
    assert "official Arch Linux live ISO" in result.stderr
    install_env.load_spec_file.assert_not_called()
    install_env.run_install.assert_not_called()


def test_install_from_and_skip_role_exclusive(install, install_env):
    """
    Test that `--from` with `--skip-role` fails before anything else, even outside the ISO and without a prompt.
    """
    install_env.is_archiso.return_value = False
    result = install("--from", "boot", "--skip-role", "system_setup", confirm=None)

    assert result.exit_code == 22
    assert "mutually exclusive" in result.stderr
    install_env.is_archiso.assert_not_called()
    install_env.run_install.assert_not_called()


def test_install_invalid_config(install, install_env):
    """
    Test that a config error stops the install before the prompt and the run.
    """
    install_env.load_spec_file.side_effect = ConfigFileNotFound("gone")
    result = install(confirm=None)

    assert result.exit_code == 10
    assert "Are you sure" not in result.output
    install_env.run_install.assert_not_called()


@pytest.mark.parametrize("status, rc", [("failed", 2), ("timeout", 254), ("canceled", 1)])
def test_install_failed_run(install, install_env, status, rc):
    """
    Test that an unsuccessful Ansible run exits with 20, reporting its status and return code.
    """
    install_env.run_install.return_value = SimpleNamespace(status=status, rc=rc)
    result = install()

    assert result.exit_code == 20
    assert f"Installation {status} (rc={rc})" in result.stderr


@pytest.mark.parametrize("flag, kwarg", [("--quiet", "quiet"), ("--force-wipe", "force_wipe")])
def test_install_flags_reach_runner(install, install_env, flag, kwarg):
    """
    Test that `--quiet` and `--force-wipe` are passed to the runner.
    """
    install(flag)
    assert install_env.run_install.call_args.kwargs[kwarg] is True


def test_install_unknown_role(install, install_env):
    """
    Test that an unknown role name is rejected by the CLI.
    """
    result = install("--from", "partitioning", confirm=None)

    assert result.exit_code == 2
    install_env.run_install.assert_not_called()


# ----------------------
# Tests - install: skipped roles
# ----------------------


@pytest.mark.parametrize(
    "from_role, skipped",
    [
        ("setup_disks", None),
        ("base_system", ["setup_disks"]),
        ("boot", ["setup_disks", "base_system"]),
        ("system_setup", ["setup_disks", "base_system", "boot"]),
    ],
)
def test_install_from_role(install, install_env, from_role, skipped):
    """
    Test that `--from` skips every role before the given one, in execution order.
    """
    install("--from", from_role)
    assert install_env.run_install.call_args.kwargs["skip_tags"] == skipped


@pytest.mark.parametrize(
    "args, skipped",
    [
        (["--skip-role", "boot"], ["boot"]),
        (["--skip-role", "system_setup", "--skip-role", "setup_disks"], ["system_setup", "setup_disks"]),
    ],
)
def test_install_skip_roles(install, install_env, args, skipped):
    """
    Test that every `--skip-role` becomes a skipped tag.
    """
    install(*args)
    assert install_env.run_install.call_args.kwargs["skip_tags"] == skipped


# ----------------------
# Tests - install: confirmation
# ----------------------


def test_install_prompt_wipe(install, install_env):
    """
    Test that a first run warns that the disk will be erased.
    """
    result = install()
    assert f"WARNING! All the data in '{DISK}' will be erased" in result.output


def test_install_prompt_reused_disk(install, install_env):
    """
    Test that a re-run in the same session says the disk is reused and how to wipe it instead.
    """
    install_env.disk_setup_done.return_value = True
    result = install()

    assert f"'{DISK}' was already set up in this session and will be reused" in result.output
    assert "use --force-wipe to start over" in result.output
    assert "WARNING" not in result.output


def test_install_prompt_force_wipe_on_rerun(install, install_env):
    """
    Test that `--force-wipe` on a re-run warns about erasing the disk again.
    """
    install_env.disk_setup_done.return_value = True
    result = install("--force-wipe")
    assert "WARNING! All the data" in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["--from", "base_system"],
        ["--from", "boot"],
        ["--skip-role", "setup_disks"],
        ["--skip-role", "setup_disks", "--force-wipe"],  # Skipping the role wins: nothing would wipe the disk
    ],
)
def test_install_prompt_disk_setup_skipped(install, install_env, args):
    """
    Test that skipping disk setup never warns about data loss and says the disk is used as it is.
    """
    result = install(*args)

    assert f"Disk setup is skipped, '{DISK}' will be used as it is" in result.output
    assert "WARNING" not in result.output


def test_install_prompt_skip_other_role_still_wipes(install, install_env):
    """
    Test that skipping a role other than disk setup still warns about the wipe.
    """
    result = install("--skip-role", "boot")
    assert "WARNING! All the data" in result.output


def test_install_declined(install, install_env):
    """
    Test that declining the prompt aborts without planning or running anything.
    """
    result = install(confirm="n\n")

    assert result.exit_code == 1
    assert "Aborted" in result.output
    install_env.Plan.assert_not_called()
    install_env.run_install.assert_not_called()


def test_install_no_confirm(install, install_env):
    """
    Test that `--no-confirm` skips the prompt and runs straight away.
    """
    result = install("--no-confirm", confirm=None)

    assert result.exit_code == 0
    assert "Are you sure" not in result.output
    install_env.run_install.assert_called_once()
