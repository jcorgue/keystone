"""
Suite of tests for the CLI commands: the root app, `validate` and `install`.
"""

import shlex
import shutil
from collections.abc import Generator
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
from keystone.cli import install as install_module
from keystone.cli.main import _version_callback, app
from keystone.contract import CONFIG_SCHEMA_VERSION, MachineConfig
from keystone.exceptions import ConfigFileNotFound, RefNotFound, RepoNotGitRoot, VolumeGroupsUnreadable
from keystone.runner import PlaybookResult
from keystone.state import STATE_PATH, AuthorizedKey, InstalledDisk, Managed, State
from tests.fixtures import DISK, DISK_BY_ID, VALID_CONFIG_FILE, VALID_HOST, VALID_REPO

WORKING_COPY = "/home/tester/keystone-config"
"""Where install clones a local repo by default: the home of the test repo's user."""
HEAD_COMMIT = "3f2a9c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a39"
"""The full commit HEAD of the test repo's checkout points to."""
PTUUID = "5f3c9a1e-7b2d-4e8f-9c61-0a4d2b7e1f33"
"""The partition table identifier of the installed disk."""
MANAGED = Managed(
    packages=["openssh", "zsh"],
    services=["sshd"],
    authorized_keys=[AuthorizedKey(user="tester", key="ssh-ed25519 A")],
    files=[],
)
"""What the test plan's run applies from the config."""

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
def install_env(monkeypatch, tmp_path, make_install, make_system, install_data, system_data):
    """
    Mock everything `install` touches: the ISO, sentinel and package checks, the repo checkout, repo loading, the git
    checks, the plan, the Ansible run and the installed disk's probes. The target's root is `target_root`, a temporary
    directory, where the state is written.

    Defaults describe a first run on the ISO, after bootstrap.sh built the running keystone's package, from a clean
    repo on branch `main`, that succeeds on a disk without a stable link. The checkout yields the repo it is given, as
    a path. Tests tweak the returned namespace.
    """

    @contextmanager
    def _checkout(source: str, ref: str | None = None) -> Generator[Path]:
        yield Path(source)

    env = SimpleNamespace(
        is_archiso=MagicMock(return_value=True),
        disk_setup_done=MagicMock(return_value=False),
        package_version=MagicMock(return_value=__version__),
        checkout=MagicMock(side_effect=_checkout),
        install_spec=make_install(install_data),
        system_spec=make_system(system_data),
        uncommitted_paths=MagicMock(return_value=[]),
        head_ref=MagicMock(return_value="main"),
        head_commit=MagicMock(return_value=HEAD_COMMIT),
        plan=MagicMock(managed=MANAGED),
        run_install=MagicMock(return_value=PlaybookResult(status="successful", rc=0)),
        disk_ptuuid=MagicMock(return_value=PTUUID),
        disk_stable_path=MagicMock(return_value=None),
        target_root=tmp_path,
    )
    env.load_host_config = MagicMock(return_value=(env.install_spec, env.system_spec))
    env.Plan = MagicMock(return_value=env.plan)

    monkeypatch.setattr("keystone.cli.install.is_archiso", env.is_archiso)
    monkeypatch.setattr("keystone.cli.install.disk_setup_done", env.disk_setup_done)
    monkeypatch.setattr("keystone.cli.install.package_version", env.package_version)
    monkeypatch.setattr("keystone.cli.install.checkout", env.checkout)
    monkeypatch.setattr("keystone.cli.install.load_host_config", env.load_host_config)
    monkeypatch.setattr("keystone.cli.install.uncommitted_paths", env.uncommitted_paths)
    monkeypatch.setattr("keystone.cli.install.head_ref", env.head_ref)
    monkeypatch.setattr("keystone.cli.install.head_commit", env.head_commit)
    monkeypatch.setattr("keystone.cli.install.disk_ptuuid", env.disk_ptuuid)
    monkeypatch.setattr("keystone.cli.install.disk_stable_path", env.disk_stable_path)
    monkeypatch.setattr("keystone.cli.install.SYSTEM_ROOT", env.target_root)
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
    assert "schema only" not in result.output
    live_system.disk_exists.assert_called_once()


def test_validate_schema_only(live_system, runner):
    """
    Test that `--schema-only` skips the live-system checks and says so.
    """
    live_system.disk_exists.return_value = False
    result = _validate(runner, "--schema-only")

    assert result.exit_code == 0
    assert "schema only" in result.output
    live_system.disk_exists.assert_not_called()


def test_validate_skips_what_it_cant_check(live_system, runner):
    """
    Test that a check this machine can't run (listing volume groups without root) is skipped with a warning naming
    it, and the config is still reported valid.
    """
    live_system.list_volume_groups.side_effect = VolumeGroupsUnreadable(["pvs"], 5, "Permission denied")
    result = _validate(runner)

    assert result.exit_code == 0
    assert "CheckSkipped" in result.stderr
    assert "`pvs`" in result.stderr


def test_validate_invalid_config(live_system, runner):
    """
    Test that an invalid config exits with 30 and lists the problems.
    """
    live_system.disk_exists.return_value = False
    result = _validate(runner)

    assert result.exit_code == 30
    assert DISK in result.stderr


def test_validate_unparseable_file(live_system, runner, tmp_path):
    """
    Test that a file that isn't valid YAML exits with its own code.
    """
    repo = tmp_path / "repo"
    shutil.copytree(VALID_REPO, repo)
    (repo / "hosts" / VALID_HOST / "config.yml").write_text("storage: [unclosed\n")
    result = _validate(runner, repo=repo)

    assert result.exit_code == 12
    assert "config.yml" in result.stderr


def test_validate_reports_every_file(live_system, runner, tmp_path):
    """
    Test that errors in several files of a host are reported in one run, each under its file.
    """
    repo = tmp_path / "repo"
    shutil.copytree(VALID_REPO, repo)
    host_dir = repo / "hosts" / VALID_HOST
    config = host_dir / "config.yml"
    config.write_text(config.read_text() + "imports: [other.yml]\nbogus_config: 1\n")
    (host_dir / "other.yml").write_text("bogus_other: 1\n")
    result = _validate(runner, repo=repo)

    assert result.exit_code == 30
    assert result.stderr.index(f"hosts/{VALID_HOST}/config.yml") < result.stderr.index("bogus_config")
    assert result.stderr.index(f"hosts/{VALID_HOST}/other.yml") < result.stderr.index("bogus_other")


def test_validate_unknown_field(live_system, runner, tmp_path):
    """
    Test that an unknown field is explained, with the installed version, and any other error keeps Pydantic's message.
    """
    repo = tmp_path / "repo"
    shutil.copytree(VALID_REPO, repo)
    config = repo / "hosts" / VALID_HOST / "config.yml"
    config.write_text(config.read_text() + "packages: {install_flatpak: true, install_paru: 7}\n")
    result = _validate(runner, repo=repo)

    assert result.exit_code == 30
    lines = [line.strip("│ ") for line in result.stderr.splitlines()]
    unknown = lines.index("packages.install_flatpak")
    assert lines[unknown + 1] == f"Unknown field: a typo, or one from a keystone newer than {__version__}"
    assert "Input should be a valid boolean" in lines[lines.index("packages.install_paru") + 1]
    assert "Extra inputs" not in result.stderr


def test_validate_host_not_a_hostname(live_system, runner, tmp_path):
    """
    Test that the directory of a host can have a name that isn't a valid hostname, unlike the ones `init` creates.
    """
    repo = tmp_path / "repo"
    shutil.copytree(VALID_REPO, repo)
    (repo / "hosts" / VALID_HOST).rename(repo / "hosts/some.host")
    result = runner.invoke(app, ["validate", str(repo), "--host", "some.host"])

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("command", ["validate", "install"])
def test_common_host(install_env, runner, command):
    """
    Test that `common`, the directory every host shares, is rejected as a host while parsing the command line.
    """
    result = runner.invoke(app, [command, str(VALID_REPO), "--host", "common"])

    assert result.exit_code == 2
    assert "--host" in result.stderr
    assert "hosts/common" in result.stderr
    install_env.run_install.assert_not_called()


def test_validate_not_a_repo(live_system, runner, tmp_path):
    """
    Test that a directory without a manifest exits with its own code, naming the directory.
    """
    result = _validate(runner, repo=tmp_path)

    assert result.exit_code == 51
    assert str(tmp_path) in result.stderr


def test_validate_unknown_host(live_system, runner):
    """
    Test that a host that isn't in the repo exits with its own code.
    """
    result = runner.invoke(app, ["validate", str(VALID_REPO), "--host", "laptop"])

    assert result.exit_code == 14
    assert "'laptop'" in result.stderr


def test_validate_working_tree(live_system, runner, config_origin):
    """
    Test that a local repo without `--ref` is validated as it is: its working tree, uncommitted changes included.
    """
    (config_origin.path / "hosts" / VALID_HOST / "config.yml").write_text(VALID_CONFIG_FILE.read_text())
    result = _validate(runner, repo=config_origin.path)

    assert result.exit_code == 0


@pytest.mark.parametrize("ref", ["v1", "dev"])
def test_validate_ref(live_system, runner, config_origin, ref):
    """
    Test that `--ref` validates that ref, not the working tree, and says which ref it validated.
    """
    result = _validate(runner, "--ref", ref, repo=config_origin.path)

    assert result.exit_code == 0
    assert str(config_origin.path) in result.output
    assert ref in result.output


def test_validate_ref_not_found(live_system, runner, config_origin):
    """
    Test that an unknown ref exits with its own code.
    """
    result = _validate(runner, "--ref", "v9", repo=config_origin.path)

    assert result.exit_code == 54
    assert "'v9'" in result.stderr


# ----------------------
# Tests - install: preconditions
# ----------------------


def test_install_success(install, install_env):
    """
    Test a successful first run: the config is fully validated, planned and run, and the command exits with 0.

    A local repo without `--ref` is read from its working tree; only the manifest and the hosts must be committed
    (other files in the repo don't matter); and the config is never validated schema-only, since the live-system
    checks protect the disk.
    """
    result = install()

    assert result.exit_code == 0
    install_env.checkout.assert_called_once_with(str(VALID_REPO), None)
    install_env.uncommitted_paths.assert_called_once_with(VALID_REPO, ["keystone.yml", "hosts"])
    install_env.load_host_config.assert_called_once_with(VALID_REPO, VALID_HOST)
    install_env.Plan.assert_called_once_with(
        install_env.install_spec,
        install_env.system_spec,
        MachineConfig(repo=WORKING_COPY, ref="main", host=VALID_HOST),
        VALID_REPO,
    )
    install_env.run_install.assert_called_once_with(install_env.plan, quiet=False, skip_tags=None, wipe_disk=True)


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
    assert "--clone-to" in result.output
    install_env.checkout.assert_not_called()


def test_install_clone_to_with_url(install, install_env):
    """
    Test that `--clone-to` with a URL is refused before anything else: a URL gets no working copy.
    """
    result = install("--clone-to", "/srv/config", repo="https://example.com/config.git")

    assert result.exit_code == 23
    install_env.checkout.assert_not_called()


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
    install_env.uncommitted_paths.return_value = ["hosts/test/config.yml"]
    result = install(*args, repo=repo)

    assert result.exit_code == 0
    install_env.checkout.assert_called_once_with(repo, ref)
    install_env.uncommitted_paths.assert_not_called()


def test_install_uncommitted_changes(install, install_env):
    """
    Test that uncommitted config stops the install before the prompt, listing the paths to commit.
    """
    install_env.uncommitted_paths.return_value = ["hosts/test/config.yml", "hosts/test/notes.txt"]
    result = install(confirm=None)

    assert result.exit_code == 53
    assert "hosts/test/config.yml, hosts/test/notes.txt" in result.stderr
    install_env.run_install.assert_not_called()


def test_install_repo_not_git(install, install_env):
    """
    Test that a local repo that isn't a git repository is rejected with its own code, naming it.
    """
    install_env.uncommitted_paths.side_effect = RepoNotGitRoot(Path("/x"))
    result = install(confirm=None)

    assert result.exit_code == 52
    assert "'/x'" in result.stderr
    install_env.run_install.assert_not_called()


def test_install_ref_not_found(install, install_env):
    """
    Test that an unknown ref stops the install before the prompt.
    """
    install_env.checkout.side_effect = RefNotFound("v9", str(VALID_REPO))
    result = install("--ref", "v9", confirm=None)

    assert result.exit_code == 54
    assert "'v9'" in result.stderr
    install_env.load_host_config.assert_not_called()
    install_env.run_install.assert_not_called()


def test_install_outside_iso(install, install_env):
    """
    Test that install refuses to run outside the Arch ISO, before loading the config.
    """
    install_env.is_archiso.return_value = False
    result = install()

    assert result.exit_code == 21
    install_env.load_host_config.assert_not_called()
    install_env.run_install.assert_not_called()


def test_install_without_keystone_package(install, install_env):
    """
    Test that install refuses to start, before the prompt, without the package bootstrap.sh builds for the target.
    """
    install_env.package_version.return_value = None
    result = install(confirm=None)

    assert result.exit_code == 24
    assert "/tmp/keystone.pkg.tar.zst" in result.stderr
    assert "bootstrap.sh" in result.stderr
    install_env.run_install.assert_not_called()


def test_install_keystone_package_of_another_version(install, install_env):
    """
    Test that install refuses a package of another keystone version than the running one, before the prompt.
    """
    install_env.package_version.return_value = "0.0.1"
    result = install(confirm=None)

    assert result.exit_code == 25
    assert "0.0.1" in result.stderr
    assert __version__ in result.stderr
    install_env.run_install.assert_not_called()


@pytest.mark.parametrize("args", [("--from", "boot"), ("--skip-role", "pacstrap")])
def test_install_needs_the_package_whatever_roles_run(install, install_env, args):
    """
    Test that the package is required even when roles are skipped: the play that installs it always runs.
    """
    install_env.package_version.return_value = None
    result = install(*args, confirm=None)

    assert result.exit_code == 24
    install_env.run_install.assert_not_called()


def test_install_invalid_config(install, install_env):
    """
    Test that a config error stops the install before the prompt and the run.
    """
    install_env.load_host_config.side_effect = ConfigFileNotFound(Path("gone"))
    result = install(confirm=None)

    assert result.exit_code == 10
    install_env.uncommitted_paths.assert_not_called()
    install_env.run_install.assert_not_called()


def test_install_from_and_skip_role_exclusive(install, install_env):
    """
    Test that `--from` with `--skip-role` fails before anything else, even outside the ISO and without a prompt.
    """
    install_env.is_archiso.return_value = False
    result = install("--from", "boot", "--skip-role", "desktop", confirm=None)

    assert result.exit_code == 22
    assert "--from" in result.stderr
    assert "--skip-role" in result.stderr
    install_env.is_archiso.assert_not_called()
    install_env.run_install.assert_not_called()


@pytest.mark.parametrize("status, rc", [("failed", 2), ("timeout", 254), ("canceled", 1)])
def test_install_failed_run(install, install_env, status, rc):
    """
    Test that an unsuccessful Ansible run exits with 20, reporting its status and return code.
    """
    install_env.run_install.return_value = PlaybookResult(status=status, rc=rc)
    result = install()

    assert result.exit_code == 20
    assert status in result.stderr
    assert f"rc={rc}" in result.stderr


@pytest.mark.parametrize(
    "args, options",
    [
        ([], []),
        (["--ref", "v1.0.1", "--clone-to", "/srv/config"], ["--ref", "v1.0.1", "--clone-to", "/srv/config"]),
        (["--quiet", "--no-confirm", "--force-wipe"], []),  # The user's choice for each run, never repeated
    ],
)
def test_install_failed_in_a_role(install, install_env, args, options):
    """
    Test that a run that stopped in a role names the role and task, and the command that resumes from that role with
    the same repo, host, `--ref` and `--clone-to`.
    """
    install_env.run_install.return_value = PlaybookResult(
        "failed", 2, failed_role="network", failed_task="Ensure Wi-Fi"
    )
    result = install(*args)
    resume = ["keystone", "install", "--host", VALID_HOST, *options, "--from", "network", str(VALID_REPO)]

    assert result.exit_code == 20
    assert "'network'" in result.stderr
    assert "'Ensure Wi-Fi'" in result.stderr
    assert shlex.join(resume) in result.stderr


@pytest.mark.parametrize("role", [None, "not_a_role"])
def test_install_failed_outside_a_role(install, install_env, role):
    """
    Test that a run that stopped outside a role, or in one `--from` doesn't take, names the task and offers no command
    to resume.
    """
    install_env.run_install.return_value = PlaybookResult("failed", 2, failed_role=role, failed_task="Check internet")
    result = install()

    assert result.exit_code == 20
    assert "'Check internet'" in result.stderr
    assert "--from" not in result.stderr


@pytest.mark.parametrize(
    "role, command",
    [
        ("setup_disks", ["keystone", "install", "--host", "h", "--from", "setup_disks", "repo"]),
        ("boot", ["keystone", "install", "--host", "h", "--from", "boot", "repo"]),
        (None, None),
        ("not_a_role", None),
    ],
)
def test_resume_command(role, command):
    """
    Test that the resume command takes `--from` only for an install role.
    """
    assert install_module._resume_command("repo", "h", None, None, role) == command


@pytest.mark.parametrize(
    "repo, args, followed, label",
    [
        (str(VALID_REPO), [], WORKING_COPY, "Config"),
        ("https://example.com/config.git", ["--ref", "v1.0.1"], "https://example.com/config.git", "Follows"),
    ],
)
def test_install_prints_summary(install, install_env, repo, args, followed, label):
    """
    Test that a successful install prints what it installed: the host, disk, layout, user, the commit with the ref the
    machine follows, and the working copy of a local repo or the URL of a remote one, then the next steps.
    """
    result = install(*args, repo=repo)
    lines = [" ".join(line.strip("│ ").split()) for line in result.stdout.splitlines()]
    ref = args[1] if args else "main"
    storage = install_env.install_spec.storage

    assert result.exit_code == 0
    assert f"Host {VALID_HOST}" in lines
    assert f"Disk {storage.disk}" in lines
    assert f"Layout {storage.layout}" in lines
    assert f"User {install_env.system_spec.system.user.name}" in lines
    assert f"Commit {HEAD_COMMIT[:12]} ({ref})" in lines
    assert f"{label} {followed}" in lines
    assert install_env.system_spec.system.user.name in lines[-2]  # Last step: log in as the user


def test_install_summary_encrypted(secrets_env, install, install_env, make_install, install_data):
    """
    Test that the summary says the disk is encrypted.
    """
    install_data["storage"]["encryption"] = {"enabled": True}
    install_env.install_spec = make_install(install_data)
    install_env.load_host_config.return_value = (install_env.install_spec, install_env.system_spec)
    result = install()

    assert result.exit_code == 0
    assert f"{install_env.install_spec.storage.layout}, encrypted" in result.stdout


def _written_state(install_env: SimpleNamespace) -> State:
    """
    Return the state `install` wrote under the test's target root.
    """
    return State.model_validate_json((install_env.target_root / STATE_PATH).read_text())


def test_install_writes_the_state(install, install_env):
    """
    Test that a successful install records what it decided and generation 1: the install snapshot, the disk's
    partition table identifier, the user, the full commit installed and what the run applied.
    """
    result = install()

    assert result.exit_code == 0
    state = _written_state(install_env)
    assert state.install.snapshot == install_env.install_spec.snapshot()
    assert state.install.disk == InstalledDisk(ptuuid=PTUUID, stable_path=DISK)
    assert state.install.user == install_env.system_spec.system.user.name
    [generation] = state.generations
    assert (generation.number, generation.commit, generation.managed) == (1, HEAD_COMMIT, MANAGED)
    install_env.disk_ptuuid.assert_called_once_with(DISK)


def test_install_records_the_stable_path(install, install_env):
    """
    Test that the state names the disk by its stable link, when it has one, for later messages.
    """
    install_env.disk_stable_path.return_value = DISK_BY_ID
    install()

    assert _written_state(install_env).install.disk.stable_path == DISK_BY_ID


@pytest.mark.parametrize("args", [[], ["--ref", "v1.0.1"]])
def test_install_records_the_commit_not_the_ref(install, install_env, args):
    """
    Test that the state records the full commit installed, while the machine follows the branch or the ref given.
    """
    install(*args)

    assert _written_state(install_env).generations[0].commit == HEAD_COMMIT
    install_env.head_commit.assert_called_once_with(VALID_REPO)


def test_install_failed_run_writes_no_state(install, install_env):
    """
    Test that a failed run leaves no state, so the last generation always describes a run that completed.
    """
    install_env.run_install.return_value = PlaybookResult(status="failed", rc=2)
    install()

    assert not (install_env.target_root / STATE_PATH).exists()
    install_env.disk_ptuuid.assert_not_called()


def test_install_disk_without_identifier(install, install_env):
    """
    Test that a disk without a partition table identifier after the install exits with 26 and writes no state.
    """
    install_env.disk_ptuuid.return_value = None
    result = install()

    assert result.exit_code == 26
    assert f"'{DISK}'" in result.stderr
    assert not (install_env.target_root / STATE_PATH).exists()


def test_install_quiet_reaches_runner(install, install_env):
    """
    Test that `--quiet` is passed to the runner.
    """
    install("--quiet")
    assert install_env.run_install.call_args.kwargs["quiet"] is True


@pytest.mark.parametrize(
    "setup_done, args, wipe_disk",
    [
        (False, [], True),  # A first run sets the disk up
        (True, [], False),  # A re-run in the same session keeps that setup
        (True, ["--force-wipe"], True),  # ... unless asked to set the disk up again
        (False, ["--skip-role", "boot"], True),  # Skipping another role changes nothing
        (True, ["--skip-role", "setup_disks"], False),
        (True, ["--skip-role", "setup_disks", "--force-wipe"], False),  # Nothing wipes the disk without its role
        (True, ["--from", "boot"], False),
    ],
)
def test_install_wipe_disk(install, install_env, setup_done, args, wipe_disk):
    """
    Test that the runner is told to wipe the disk when the install sets it up from scratch, and only then.
    """
    install_env.disk_setup_done.return_value = setup_done

    result = install(*args)

    assert result.exit_code == 0, result.output
    assert install_env.run_install.call_args.kwargs["wipe_disk"] is wipe_disk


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
    "args, skipped",
    [
        (["--from", "setup_disks"], None),
        (["--from", "pacstrap"], ["setup_disks"]),
        (["--from", "system"], ["setup_disks", "pacstrap"]),
        (["--from", "packages"], ["setup_disks", "pacstrap", "system", "network"]),
        (
            ["--from", "boot"],
            ["setup_disks", "pacstrap", "system", "network", "packages", "desktop", "security"],
        ),
        (["--skip-role", "boot"], ["boot"]),
        (["--skip-role", "desktop", "--skip-role", "setup_disks"], ["desktop", "setup_disks"]),
    ],
)
def test_install_skipped_roles(install, install_env, args, skipped):
    """
    Test that `--from` skips every role before the given one, in execution order, and every `--skip-role` becomes a
    skipped tag.
    """
    install(*args)
    assert install_env.run_install.call_args.kwargs["skip_tags"] == skipped


# ----------------------
# Tests - install: confirmation
# ----------------------


@pytest.mark.parametrize(
    "rerun, args",
    [
        (False, []),
        (True, ["--force-wipe"]),  # A re-run that asks to erase the disk again
        (False, ["--skip-role", "boot"]),  # Skipping a role other than disk setup
    ],
)
def test_install_prompt_wipe(install, install_env, rerun, args):
    """
    Test that the prompt warns that the disk will be erased whenever disk setup will wipe it.
    """
    install_env.disk_setup_done.return_value = rerun
    result = install(*args)
    assert f"WARNING! All the data in '{DISK}' will be erased" in result.output


def test_install_prompt_reused_disk(install, install_env):
    """
    Test that a re-run in the same session says the disk is reused and how to wipe it instead.
    """
    install_env.disk_setup_done.return_value = True
    result = install()

    assert "--force-wipe" in result.output
    assert "WARNING" not in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["--from", "system"],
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


def test_install_declined(install, install_env):
    """
    Test that declining the prompt aborts without planning or running anything.
    """
    result = install(confirm="n\n")

    assert result.exit_code == 1
    install_env.Plan.assert_not_called()
    install_env.run_install.assert_not_called()


def test_install_no_confirm(install, install_env):
    """
    Test that `--no-confirm` skips the prompt and runs straight away.
    """
    result = install("--no-confirm", confirm=None)

    assert result.exit_code == 0
    install_env.run_install.assert_called_once()
