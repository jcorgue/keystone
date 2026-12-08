"""
Suite of tests for the CLI commands: the root app, `validate` and `install`.
"""

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import MagicMock

import pytest
import typer
from click.testing import Result
from typer.testing import CliRunner

from keystone.__version__ import __version__
from keystone.cli.main import _version_callback, app
from keystone.contract import CONFIG_SCHEMA_VERSION, MachineConfig
from keystone.exceptions import ConfigFileNotFound, InvalidRepo, RefNotFound
from tests.fixtures import DISK, VALID_HOST, VALID_REPO

WORKING_COPY = "/home/tester/keystone-config"
"""Where install clones a local repo by default: the home of the test repo's user."""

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
def install_env(monkeypatch, make_install, make_system, install_data, system_data):
    """
    Mock everything `install` touches: the ISO and sentinel checks, the repo checkout, repo loading, the git checks,
    the plan and the Ansible run.

    Defaults describe a first run on the ISO, from a clean repo on branch `main`, that succeeds. The checkout yields
    the repo it is given, as a path. Tests tweak the returned namespace.
    """

    @contextmanager
    def _checkout(source: str, ref: str | None = None) -> Iterator[Path]:
        yield Path(source)

    env = SimpleNamespace(
        is_archiso=MagicMock(return_value=True),
        disk_setup_done=MagicMock(return_value=False),
        checkout=MagicMock(side_effect=_checkout),
        install_spec=make_install(install_data),
        system_spec=make_system(system_data),
        uncommitted_paths=MagicMock(return_value=[]),
        head_ref=MagicMock(return_value="main"),
        plan=MagicMock(),
        run_install=MagicMock(return_value=SimpleNamespace(status="successful", rc=0)),
    )
    env.load_host_config = MagicMock(return_value=(env.install_spec, env.system_spec))
    env.Plan = MagicMock(return_value=env.plan)

    monkeypatch.setattr("keystone.cli.install.is_archiso", env.is_archiso)
    monkeypatch.setattr("keystone.cli.install.disk_setup_done", env.disk_setup_done)
    monkeypatch.setattr("keystone.cli.install.checkout", env.checkout)
    monkeypatch.setattr("keystone.cli.install.load_host_config", env.load_host_config)
    monkeypatch.setattr("keystone.cli.install.uncommitted_paths", env.uncommitted_paths)
    monkeypatch.setattr("keystone.cli.install.head_ref", env.head_ref)
    monkeypatch.setattr("keystone.cli.install.Plan", env.Plan)
    monkeypatch.setattr("keystone.cli.install.run_install", env.run_install)
    return env


@pytest.fixture
def install(runner, install_env):
    """
    Invoke `keystone install` on the test host of a repo (the test repo by default) with the given arguments and
    confirmation input.
    """

    def _install(*args: str, repo: str = str(VALID_REPO), confirm: str | None = "y\n"):
        return runner.invoke(app, ["install", repo, "--host", VALID_HOST, *args], input=confirm)

    return _install


def _validate(runner: CliRunner, *args: str, repo: Path = VALID_REPO) -> Result:
    """
    Invoke `keystone validate` on the test host of the valid test repo, or of another repo.
    """
    return runner.invoke(app, ["validate", str(repo), "--host", VALID_HOST, *args])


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
def test_missing_host_rejected_by_cli(runner, command):
    """
    Test that `--host` is required: there is no host to fall back to.
    """
    result = runner.invoke(app, [command, str(VALID_REPO)])

    assert result.exit_code == 2
    assert "--host" in result.output


# ----------------------
# Tests - validate
# ----------------------


def test_validate_valid_config(live_system, runner):
    """
    Test that valid files pass full validation and report success.
    """
    result = _validate(runner)

    assert result.exit_code == 0
    assert "is valid" in result.output
    assert "schema only" not in result.output
    live_system.disk_exists.assert_called_once()


def test_validate_schema_only(live_system, runner):
    """
    Test that `--schema-only` skips the live-system checks and says so.
    """
    live_system.disk_exists.return_value = False
    result = _validate(runner, "--schema-only")

    assert result.exit_code == 0
    assert "is valid - (schema only)" in result.output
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
    repo = tmp_path / "repo"
    shutil.copytree(VALID_REPO, repo)
    (repo / "hosts" / VALID_HOST / "install.yml").write_text("disks: [unclosed\n")
    result = _validate(runner, repo=repo)

    assert result.exit_code == 12
    assert "is not valid YAML" in result.stderr


def test_validate_reports_every_file(live_system, runner, tmp_path):
    """
    Test that errors in both host files are reported in one run, each under its file.
    """
    repo = tmp_path / "repo"
    shutil.copytree(VALID_REPO, repo)
    for name in ("install.yml", "system.yml"):
        path = repo / "hosts" / VALID_HOST / name
        path.write_text(path.read_text() + f"bogus_{name.removesuffix('.yml')}: 1\n")
    result = _validate(runner, repo=repo)

    assert result.exit_code == 30
    assert "2 validation errors" in result.stderr
    assert result.stderr.index(f"hosts/{VALID_HOST}/install.yml") < result.stderr.index("bogus_install")
    assert result.stderr.index(f"hosts/{VALID_HOST}/system.yml") < result.stderr.index("bogus_system")


def test_validate_not_a_repo(live_system, runner, tmp_path):
    """
    Test that a directory without a manifest exits with the invalid repo code.
    """
    result = _validate(runner, repo=tmp_path)

    assert result.exit_code == 13
    assert "is not a keystone config repo" in result.stderr


def test_validate_unknown_host(live_system, runner):
    """
    Test that a host that isn't in the repo exits with its own code.
    """
    result = runner.invoke(app, ["validate", str(VALID_REPO), "--host", "laptop"])

    assert result.exit_code == 14
    assert "Host 'laptop' not found" in result.stderr


def test_validate_working_tree(live_system, runner, config_origin):
    """
    Test that a local repo without `--ref` is validated as it is: its working tree, uncommitted changes included.
    """
    (config_origin.path / "hosts" / VALID_HOST / "install.yml").write_text(
        (VALID_REPO / "hosts" / VALID_HOST / "install.yml").read_text()
    )
    result = _validate(runner, repo=config_origin.path)

    assert result.exit_code == 0


@pytest.mark.parametrize("ref", ["v1", "dev"])
def test_validate_ref(live_system, runner, config_origin, ref):
    """
    Test that `--ref` validates that ref, not the working tree, and says which ref it validated.
    """
    result = _validate(runner, "--ref", ref, repo=config_origin.path)

    assert result.exit_code == 0
    assert f"in {config_origin.path} at {ref} is valid" in result.output


def test_validate_ref_not_found(live_system, runner, config_origin):
    """
    Test that an unknown ref exits with its own code.
    """
    result = _validate(runner, "--ref", "v9", repo=config_origin.path)

    assert result.exit_code == 16
    assert "Ref 'v9' not found" in result.stderr


# ----------------------
# Tests - install: preconditions
# ----------------------


def test_install_success(install, install_env):
    """
    Test a successful first run: the config is fully validated, planned and run, and the command exits with 0.
    """
    result = install()

    assert result.exit_code == 0
    install_env.Plan.assert_called_once_with(
        install_env.install_spec,
        install_env.system_spec,
        MachineConfig(repo=WORKING_COPY, ref="main", host=VALID_HOST),
        VALID_REPO,
    )
    install_env.run_install.assert_called_once_with(install_env.plan, quiet=False, skip_tags=None, force_wipe=False)


@pytest.mark.parametrize(
    "repo, args, ref, followed, clone_from",
    [
        (str(VALID_REPO), [], "main", WORKING_COPY, VALID_REPO),
        (str(VALID_REPO), ["--ref", "v1.0.1"], "v1.0.1", WORKING_COPY, VALID_REPO),
        ("https://example.com/config.git", [], "main", "https://example.com/config.git", None),
        ("https://example.com/config.git/", ["--ref", "0123abc"], "0123abc", "https://example.com/config.git/", None),
    ],
)
def test_install_records_machine(install, install_env, repo, args, ref, followed, clone_from):
    """
    Test what the machine file records: a URL exactly as given, and a local repo through the working copy cloned
    from it in the user's home. The ref is the one given or, without `--ref`, the point HEAD of the checkout is at.
    """
    install(*args, repo=repo)

    _, _, machine, cloned = install_env.Plan.call_args.args
    assert machine == MachineConfig(repo=followed, ref=ref, host=VALID_HOST)
    assert cloned == clone_from
    if args:
        install_env.head_ref.assert_not_called()
    else:
        install_env.head_ref.assert_called_once_with(Path(repo))


def test_install_clone_to(install, install_env):
    """
    Test that `--clone-to` moves the working copy, and the machine file follows it.
    """
    result = install("--clone-to", "/srv/config")

    assert result.exit_code == 0, result.output
    _, _, machine, cloned = install_env.Plan.call_args.args
    assert machine.repo == "/srv/config"
    assert cloned == VALID_REPO


def test_install_clones_from_absolute_path(install, install_env, monkeypatch):
    """
    Test that a relative repo path reaches the plan as absolute: Ansible doesn't run from the user's directory.
    """
    monkeypatch.chdir(VALID_REPO.parent)

    result = install(repo=VALID_REPO.name)

    assert result.exit_code == 0, result.output
    assert install_env.Plan.call_args.args[3] == VALID_REPO


def test_install_clone_to_must_be_absolute(install, install_env):
    """
    Test that a relative `--clone-to` is rejected while parsing the command line: it names a path on the target.
    """
    result = install("--clone-to", "config")

    assert result.exit_code == 2
    assert "must be an absolute path on the installed system" in result.output
    install_env.checkout.assert_not_called()


def test_install_clone_to_with_url(install, install_env):
    """
    Test that `--clone-to` with a URL is refused before anything else: a URL gets no working copy.
    """
    result = install("--clone-to", "/srv/config", repo="https://example.com/config.git")

    assert result.exit_code == 22
    assert "--clone-to is only for a local repo" in result.output
    install_env.checkout.assert_not_called()


def test_install_validates_fully(install, install_env):
    """
    Test that install never uses schema-only validation: the live-system checks protect the disk.
    """
    install()
    install_env.load_host_config.assert_called_once_with(VALID_REPO, VALID_HOST)


def test_install_checks_only_config_paths(install, install_env):
    """
    Test that only the manifest and the hosts are required to be committed: other files in the repo don't matter.
    """
    install()
    install_env.uncommitted_paths.assert_called_once_with(VALID_REPO, ["keystone.yml", "hosts"])


def test_install_uncommitted_changes(install, install_env):
    """
    Test that uncommitted config stops the install before the prompt, listing the paths to commit.
    """
    install_env.uncommitted_paths.return_value = ["hosts/test/system.yml", "hosts/test/notes.txt"]
    result = install(confirm=None)

    assert result.exit_code == 15
    assert "hosts/test/system.yml, hosts/test/notes.txt" in result.stderr
    assert "Are you sure" not in result.output
    install_env.run_install.assert_not_called()


def test_install_repo_not_git(install, install_env):
    """
    Test that a local repo that isn't a git repository is rejected as invalid, with the reason.
    """
    install_env.uncommitted_paths.side_effect = InvalidRepo("'/x' is not the root of a git repository")
    result = install(confirm=None)

    assert result.exit_code == 13
    assert "'/x' is not the root of a git repository" in result.stderr
    install_env.run_install.assert_not_called()


def test_install_local_working_tree(install, install_env):
    """
    Test that a local repo without `--ref` is read from its working tree.
    """
    install()
    install_env.checkout.assert_called_once_with(str(VALID_REPO), None)


@pytest.mark.parametrize(
    "repo, args, ref",
    [
        (str(VALID_REPO), ["--ref", "v1.0.1"], "v1.0.1"),
        ("https://example.com/config.git", [], None),
        ("https://example.com/config.git", ["--ref", "main"], "main"),
    ],
)
def test_install_clone_skips_commit_check(install, install_env, repo, args, ref):
    """
    Test that a ref or a URL is installed from a clone, which is one commit by construction: the uncommitted
    changes of a working tree don't matter.
    """
    install_env.uncommitted_paths.return_value = ["hosts/test/system.yml"]
    result = install(*args, repo=repo)

    assert result.exit_code == 0
    install_env.checkout.assert_called_once_with(repo, ref)
    install_env.uncommitted_paths.assert_not_called()


def test_install_ref_not_found(install, install_env):
    """
    Test that an unknown ref stops the install before the prompt.
    """
    install_env.checkout.side_effect = RefNotFound("Ref 'v9' not found")
    result = install("--ref", "v9", confirm=None)

    assert result.exit_code == 16
    assert "Ref 'v9' not found" in result.stderr
    install_env.load_host_config.assert_not_called()
    install_env.run_install.assert_not_called()


def test_install_outside_iso(install, install_env):
    """
    Test that install refuses to run outside the Arch ISO, before loading the config.
    """
    install_env.is_archiso.return_value = False
    result = install()

    assert result.exit_code == 21
    assert "official Arch Linux live ISO" in result.stderr
    install_env.load_host_config.assert_not_called()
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
    install_env.load_host_config.side_effect = ConfigFileNotFound("gone")
    result = install(confirm=None)

    assert result.exit_code == 10
    assert "Are you sure" not in result.output
    install_env.uncommitted_paths.assert_not_called()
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

    assert f"'{DISK}' is already partitioned from an earlier run, so partitioning will be skipped" in result.output
    assert "use --force-wipe for a full reinstall" in result.output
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
