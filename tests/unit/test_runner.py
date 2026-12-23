"""
Suite of tests for `runner`: the inventory per lifecycle and `run_install`, the wrapper around ansible-runner.
"""

import json
import stat
import sys
from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import ansible_runner
import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

from keystone import runner
from keystone.__version__ import __issues_url__
from tests.fixtures import LUKS_ENV_VAR, LUKS_PASSPHRASE, PASSWORD_HASH, WIFI_ENV_VAR

# ----------------------
# Fixtures
# ----------------------


def _event(name: str, ignore_errors: bool | None = None, **data: str) -> dict:
    """
    Build an ansible-runner event: its name and its data. A task outside a role has no `role` in it.
    """
    return {"event": name, "event_data": {"ignore_errors": ignore_errors, **data}}


def _option(command: list[str], flag: str) -> str:
    """
    Return the value that follows `flag` in a command line.
    """
    return command[command.index(flag) + 1]


def _extra_vars_args(command: list[str]) -> list[str]:
    """
    Return the value of every `-e` in a command line.
    """
    return [command[i + 1] for i, arg in enumerate(command) if arg == "-e"]


def _extravars(command: list[str]) -> dict:
    """
    Return the extravars a command line passes inline (`-e '{...}'`).
    """
    (inline,) = [arg for arg in _extra_vars_args(command) if not arg.startswith("@")]
    return json.loads(inline)


def _vars_file_path(command: list[str]) -> Path:
    """
    Return the path of the extra vars file a command line passes (`-e @<path>`).
    """
    (path,) = [arg.removeprefix("@") for arg in _extra_vars_args(command) if arg.startswith("@")]
    return Path(path)


class _UnsafeLoader(yaml.SafeLoader):
    """
    Loads `!unsafe` strings as plain strings, to compare a vars file with the data it was written from.
    """


def _construct_unsafe(loader: yaml.SafeLoader, node: yaml.Node) -> str:
    assert isinstance(node, yaml.ScalarNode)
    return str(loader.construct_scalar(node))


_UnsafeLoader.add_constructor("!unsafe", _construct_unsafe)


class _Color(StrEnum):
    RED = "red"


@pytest.fixture
def fake_plan() -> SimpleNamespace:
    """
    Stand-in for a `Plan` with variables, secrets and the env vars they came from.
    """
    return SimpleNamespace(
        ansible_vars={
            "system_root": "/mnt",
            "network": {"hostname": "box"},
        },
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
    Replace `ansible_runner.run` with a fake that records its kwargs, the `Runner` ansible-runner builds from them
    (without running it) and what the secrets file held during the run. It feeds `events` to the `Runner`'s event
    handler and records in `written` what the handler answered for each. Tests check what reaches the `Runner`, not
    the kwargs: with `binary=`, ansible-runner silently left `playbook=` out of the command.
    """
    result = MagicMock(spec=ansible_runner.runner.Runner, status="successful", rc=0)
    state = SimpleNamespace(kwargs=None, secrets_file=None, vars_file=None, result=result, events=[], written=None)

    def _run(**kwargs):
        state.kwargs = kwargs
        path = Path(kwargs["extravars"]["keystone_secrets_path"])
        state.secrets_file = SimpleNamespace(
            path=path,
            mode=stat.S_IMODE(path.stat().st_mode),
            content=json.loads(path.read_text()),
        )
        state.private_dir_existed = private_data_dir.is_dir()
        state.playbook_existed = (Path(kwargs["project_dir"]) / runner._PLAYBOOK).is_file()
        built = ansible_runner.interface.init_runner(**kwargs)
        assert isinstance(built, ansible_runner.runner.Runner)
        state.runner = built
        state.config = built.config
        state.command = built.config.command
        vars_path = _vars_file_path(built.config.command)
        state.vars_file = SimpleNamespace(path=vars_path, text=vars_path.read_text())
        state.inventory = json.loads(Path(_option(built.config.command, "-i")).read_text())
        # Ansible's events, through the handler the `Runner` got, as ansible-runner calls it during a run
        handler = built.event_handler
        assert handler is not None
        state.written = [handler(event) for event in state.events]
        return state.result

    monkeypatch.setattr("keystone.runner.ansible_runner.run", _run)
    return state


# ----------------------
# Tests - ansible-runner arguments
# ----------------------


@pytest.mark.parametrize("status, rc", [("successful", 0), ("failed", 2), ("canceled", 254)])
def test_run_install_returns_the_outcome(fake_run, fake_plan, status, rc):
    """
    Test that `run_install` returns the status and exit code of the `Runner` ansible-runner produced, as its own type.
    """
    fake_run.result.status, fake_run.result.rc = status, rc

    result = runner.run_install(fake_plan, wipe_disk=False)

    assert result == runner.PlaybookResult(status=status, rc=rc)
    assert result.succeeded is (status == "successful")


def test_run_install_playbook_paths(fake_run, fake_plan):
    """
    Test that ansible-playbook runs from the bundled content, with its roles and the install inventory.
    """
    runner.run_install(fake_plan, wipe_disk=False)
    project_dir = Path(fake_run.config.cwd)

    assert project_dir == Path(fake_run.kwargs["project_dir"])
    assert fake_run.playbook_existed is True  # The bundled content may only exist for the duration of the run
    assert Path(fake_run.config.env["ANSIBLE_ROLES_PATH"]) == project_dir / "roles"
    assert fake_run.inventory == runner._inventory(fake_plan, runner._Lifecycle.INSTALL)


@pytest.mark.parametrize("existing", [False, True])
def test_run_install_private_data_dir(fake_run, fake_plan, private_data_dir, existing):
    """
    Test that the stable private data dir is created with mode 0700 before ansible-runner needs it, or reused when a
    previous run left it.
    """
    if existing:
        private_data_dir.mkdir(mode=0o700)
    runner.run_install(fake_plan, wipe_disk=False)

    assert Path(fake_run.config.private_data_dir) == private_data_dir
    assert fake_run.private_dir_existed is True
    assert stat.S_IMODE(private_data_dir.stat().st_mode) == 0o700


def test_run_install_artifacts_and_env_files(fake_run, fake_plan, private_data_dir):
    """
    Test that artifacts are rotated and ansible-runner never writes extravars or envvars into `env/`: the extravars
    go on the command line instead.
    """
    runner.run_install(fake_plan, wipe_disk=False)

    assert fake_run.config.rotate_artifacts == 3
    assert not (private_data_dir / "env").exists()
    assert _extravars(fake_run.command)["keystone_lifecycle"] == "install"


def test_run_install_ansible_playbook(fake_run, fake_plan):
    """
    Test that ansible-runner runs the `ansible-playbook` of the running virtualenv, not whichever one PATH finds, on
    the bundled playbook: with `binary=`, ansible-runner leaves `playbook=` out of the command it builds.
    """
    runner.run_install(fake_plan, wipe_disk=False)
    binary = Path(fake_run.command[0])

    assert binary == Path(sys.prefix) / "bin" / "ansible-playbook"
    assert binary.is_file()
    assert "site.yml" in fake_run.command[1:]


@pytest.mark.parametrize("quiet", [True, False])
@pytest.mark.parametrize("skip_tags", [None, ["setup_disks", "pacstrap"]])
def test_run_install_passes_options(fake_run, fake_plan, quiet, skip_tags):
    """
    Test that the output options reach ansible-runner unchanged, and the skipped tags reach `ansible-playbook` as one
    `--skip-tags` with a comma-separated list.
    """
    runner.run_install(fake_plan, wipe_disk=False, quiet=quiet, skip_tags=skip_tags)
    command = fake_run.command

    assert fake_run.config.quiet is quiet
    if skip_tags is None:
        assert "--skip-tags" not in command
    else:
        assert _option(command, "--skip-tags") == "setup_disks,pacstrap"


def test_run_install_defaults(fake_run, fake_plan):
    """
    Test the defaults: quiet output, no skipped tags, and without an event handler of the caller's, every event
    written to the artifacts.
    """
    fake_run.events = [_event("runner_on_ok"), _event("runner_on_failed", role="network", task="Ensure Wi-Fi")]
    runner.run_install(fake_plan, wipe_disk=False)

    assert fake_run.config.quiet is True
    assert "--skip-tags" not in fake_run.command
    assert fake_run.written == [True, True]


@pytest.mark.parametrize("wipe_disk", [True, False])
def test_run_install_extravars(fake_run, fake_plan, wipe_disk):
    """
    Test that the inline extravars carry the lifecycle, the issues URL, the wipe flag and only the path to the secrets,
    and the extra vars file the plan under `keystone`.
    """
    runner.run_install(fake_plan, wipe_disk=wipe_disk)
    extravars = _extravars(fake_run.command)

    assert yaml.load(fake_run.vars_file.text, Loader=_UnsafeLoader) == {"keystone": fake_plan.ansible_vars}
    assert set(extravars) == {
        "keystone_lifecycle",
        "keystone_issues_url",
        "keystone_wipe_disk",
        "keystone_secrets_path",
    }
    assert extravars["keystone_lifecycle"] == "install"
    assert extravars["keystone_issues_url"] == __issues_url__
    assert extravars["keystone_wipe_disk"] is wipe_disk


# ----------------------
# Tests - unsafe config
# ----------------------


def test_vars_file_tags_every_string(fake_run, fake_plan):
    """
    Test that the extra vars file tags every string `!unsafe`, keys and `StrEnum` values included, and leaves numbers,
    booleans and null as they are.
    """
    fake_plan.ansible_vars = {
        "system_root": "/mnt",
        "ssid": "{{ 7 * 6 }}",
        "shell": _Color.RED,
        "size": 3,
        "on": True,
        "none": None,
        "l": ["a"],
    }
    runner.run_install(fake_plan, wipe_disk=False)
    tags: list[tuple[str, str]] = []

    def _walk(node: yaml.Node) -> None:
        if isinstance(node, yaml.ScalarNode):
            tags.append((node.value, node.tag))
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                _walk(item)
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                _walk(key)
                _walk(value)

    _walk(yaml.compose(fake_run.vars_file.text, Loader=_UnsafeLoader))

    assert set(tags) == {
        ("keystone", "!unsafe"),
        ("system_root", "!unsafe"),
        ("/mnt", "!unsafe"),
        ("ssid", "!unsafe"),
        ("{{ 7 * 6 }}", "!unsafe"),
        ("shell", "!unsafe"),
        ("red", "!unsafe"),
        ("size", "!unsafe"),
        ("3", "tag:yaml.org,2002:int"),
        ("on", "!unsafe"),
        ("true", "tag:yaml.org,2002:bool"),
        ("none", "!unsafe"),
        ("null", "tag:yaml.org,2002:null"),
        ("l", "!unsafe"),
        ("a", "!unsafe"),
    }


def test_vars_file(fake_run, fake_plan, private_data_dir):
    """
    Test that the extra vars file lives outside the persistent ansible-runner artifacts, readable only by its owner,
    and is deleted once the run ends; and that the config isn't on the command line, which artifacts record.
    """
    runner.run_install(fake_plan, wipe_disk=False)

    assert not fake_run.vars_file.path.is_relative_to(private_data_dir)
    assert not fake_run.vars_file.path.exists()
    assert "box" not in " ".join(fake_run.command)


@pytest.mark.parametrize(
    "dumper, rendered",
    [(runner._UnsafeDumper, "[{{ 7 * 6 }}] 4"), (yaml.SafeDumper, "[42] 4")],  # Untagged: the Jinja runs
)
def test_ansible_does_not_template_unsafe_vars(dumper, rendered):
    """
    Test, with Ansible's own loader and templar (what `-e @file` goes through), that a string written by
    `_UnsafeDumper` reaches a template as the literal text, Jinja included, while a number keeps its type.
    """
    loader = DataLoader()
    variables = loader.load(yaml.dump({"keystone": {"ssid": "{{ 7 * 6 }}", "size": 3}}, Dumper=dumper))
    templar = Templar(loader=loader, variables=variables)

    assert templar.template("[{{ keystone.ssid }}] {{ keystone.size + 1 }}") == rendered


# ----------------------
# Tests - failure
# ----------------------


@pytest.mark.parametrize("failure_event", ["runner_on_failed", "runner_on_unreachable"])
def test_run_install_records_the_failure(fake_run, fake_plan, failure_event):
    """
    Test that the result names the role and task of the first failure that isn't ignored, where the run stopped.
    """
    fake_run.result.status, fake_run.result.rc = "failed", 2
    fake_run.events = [
        _event("runner_on_ok", role="system", task="Ensure the locale"),
        _event("runner_on_failed", ignore_errors=True, role="system", task="Probe something"),
        _event(failure_event, role="network", task="Ensure Wi-Fi"),
        _event("runner_on_failed", role="boot", task="Install grub"),
    ]

    result = runner.run_install(fake_plan, wipe_disk=False)

    assert (result.failed_role, result.failed_task) == ("network", "Ensure Wi-Fi")


def test_run_install_records_a_failure_outside_a_role(fake_run, fake_plan):
    """
    Test that a failed task outside any role (a play's own tasks) is named, with no role.
    """
    fake_run.result.status, fake_run.result.rc = "failed", 2
    fake_run.events = [_event("runner_on_failed", task="Check internet connectivity")]

    result = runner.run_install(fake_plan, wipe_disk=False)

    assert (result.failed_role, result.failed_task) == (None, "Check internet connectivity")


def test_run_install_without_failure(fake_run, fake_plan):
    """
    Test that a run where nothing failed, or only ignored failures, names no role or task.
    """
    fake_run.events = [
        _event("runner_on_ok", role="system", task="Ensure the locale"),
        _event("runner_on_failed", ignore_errors=True, role="system", task="Probe something"),
    ]

    result = runner.run_install(fake_plan, wipe_disk=False)

    assert (result.failed_role, result.failed_task) == (None, None)


def test_run_install_forwards_events(fake_run, fake_plan):
    """
    Test that the caller's event handler gets every event, and its answer decides whether ansible-runner writes the
    event to the artifacts.
    """
    fake_run.events = [_event("runner_on_ok", task="A"), _event("runner_on_failed", role="network", task="B")]
    handler = MagicMock(side_effect=[True, False])

    runner.run_install(fake_plan, wipe_disk=False, event_handler=handler)

    assert [c.args[0] for c in handler.call_args_list] == fake_run.events
    assert fake_run.written == [True, False]


# ----------------------
# Tests - inventory
# ----------------------


def test_inventory_install(fake_plan):
    """
    Test that the install inventory has the live ISO, run locally, and the target, reached through arch-chroot at
    the system root.
    """
    hosts = runner._inventory(fake_plan, runner._Lifecycle.INSTALL)["all"]["hosts"]

    assert set(hosts) == {"iso", "target"}
    assert hosts["iso"] == {"ansible_host": "localhost", "ansible_connection": "local"}
    assert hosts["target"]["ansible_connection"] == "community.general.chroot"
    assert hosts["target"]["ansible_chroot_exe"] == "arch-chroot"
    assert hosts["target"]["ansible_host"] == "/mnt"


def test_inventory_apply(fake_plan):
    """
    Test that the apply inventory has no ISO host, so the ISO-only plays are skipped, and runs the target locally.
    """
    hosts = runner._inventory(fake_plan, runner._Lifecycle.APPLY)["all"]["hosts"]

    assert set(hosts) == {"target"}
    assert hosts["target"] == {"ansible_host": "localhost", "ansible_connection": "local"}


@pytest.mark.parametrize("lifecycle", list(runner._Lifecycle))
def test_inventory_common_vars(fake_plan, lifecycle):
    """
    Test that every lifecycle shares the system root, the interpreter and the secrets lookup across hosts, and no
    config value: the config reaches the roles through `keystone` only.
    """
    common_vars = runner._inventory(fake_plan, lifecycle)["all"]["vars"]

    assert set(common_vars) == {"system_root", "ansible_python_interpreter", "keystone_secrets"}
    assert common_vars["system_root"] == "/mnt"
    assert "keystone_secrets_path" in common_vars["keystone_secrets"]


@pytest.mark.parametrize("lifecycle", list(runner._Lifecycle))
def test_inventory_holds_no_secret(fake_plan, lifecycle):
    """
    Test that no secret value reaches the inventory, which ansible-runner writes into the private data dir.
    """
    dumped = json.dumps(runner._inventory(fake_plan, lifecycle))

    for value in fake_plan.secrets.values():
        assert value not in dumped


# ----------------------
# Tests - secrets
# ----------------------


def test_secrets_not_in_extravars(fake_run, fake_plan):
    """
    Test that no secret value reaches the command line, which carries the extravars.
    """
    runner.run_install(fake_plan, wipe_disk=False)
    dumped = " ".join(fake_run.command)

    for value in fake_plan.secrets.values():
        assert value not in dumped


def test_secrets_file(fake_run, fake_plan, private_data_dir):
    """
    Test that during the run the secrets file holds the plan's secrets, readable only by its owner, outside the
    persistent ansible-runner artifacts, and that it is deleted once the run ends.
    """
    runner.run_install(fake_plan, wipe_disk=False)

    assert fake_run.secrets_file.mode == 0o600
    assert fake_run.secrets_file.content == fake_plan.secrets
    assert not fake_run.secrets_file.path.is_relative_to(private_data_dir)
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
        runner.run_install(fake_plan, wipe_disk=False)
    assert not seen["path"].exists()


@pytest.mark.parametrize(
    "secret_env_vars, envvars",
    [([WIFI_ENV_VAR, LUKS_ENV_VAR], {WIFI_ENV_VAR: "", LUKS_ENV_VAR: ""}), ([], {})],
)
def test_secret_env_vars_blanked(monkeypatch, fake_run, fake_plan, secret_env_vars, envvars):
    """
    Test that the env vars secrets came from, and only those, are blanked for the child, so artifacts don't record
    them.
    """
    monkeypatch.setenv(WIFI_ENV_VAR, "wifi-secret")
    monkeypatch.setenv(LUKS_ENV_VAR, LUKS_PASSPHRASE)
    fake_plan.secret_env_vars = secret_env_vars
    runner.run_install(fake_plan, wipe_disk=False)
    env = fake_run.config.env

    assert {name: env[name] for name in (WIFI_ENV_VAR, LUKS_ENV_VAR) if env[name] == ""} == envvars


def test_collections_path(fake_run, fake_plan):
    """
    Test that Ansible looks for collections only in the directory next to the running virtualenv.
    """
    runner.run_install(fake_plan, wipe_disk=False)
    envvars = fake_run.config.env

    assert envvars["ANSIBLE_COLLECTIONS_PATH"] == str(Path(sys.prefix) / "ansible-collections")
    assert envvars["ANSIBLE_COLLECTIONS_SCAN_SYS_PATH"] == "False"


# ----------------------
# Tests - result type
# ----------------------


def test_run_install_rejects_non_runner(fake_run, fake_plan):
    """
    Test that anything other than a `Runner` (only possible with `streamer=`) raises a TypeError.
    """
    fake_run.result = object()

    with pytest.raises(TypeError, match="returned object, expected Runner"):
        runner.run_install(fake_plan, wipe_disk=False)
