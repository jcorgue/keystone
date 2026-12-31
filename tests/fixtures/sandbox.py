"""
A QEMU virtual machine driven through `sandbox.sh`, and the steps the integration tests run in it.

Two layers, so that each changes for one reason only:

- `Sandbox` is a keystone-agnostic VM driver: start and stop, run commands over SSH (with sudo), type on the
  keyboard, read the serial console. It changes when `sandbox.sh` or QEMU do.
- `KeystoneSandbox` adds what the tests do with keystone in it (bootstrap, init, install, boot the installed disk) and
  the checks on the result. It changes when keystone's CLI or repo format do.

Each `Sandbox` has its own directory and SSH port, so several can run at once; they share the cached ISO.
"""

import contextlib
import json
import os
import re
import shlex
import socket
import subprocess
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from tests.fixtures.constants import LIVE_REPO, REPO_ROOT

# ----------------------
# Constants
# ----------------------

_SANDBOX_SCRIPT = "sandbox.sh"

_ISO_DIR = Path(os.environ.get("SANDBOX_ISO_DIR", REPO_ROOT / ".test_environment"))
"""Where `sandbox.sh` caches the ISO: shared by every VM, so it is only downloaded once."""

_LIVE_SOURCE = "/media/keystone"
"""Where cloud-init mounts the VM's `checkout` in the live system."""

TARGET_DISK = "/dev/vda"
"""The VM's main disk, where every install goes. QEMU names virtio disks in the order of its command line, and
`sandbox.sh` attaches this one first: `start` checks it, so a change in the order fails there, not in a test."""
TARGET_DISK_BY_ID = "/dev/disk/by-id/virtio-keystone-vda"
"""The stable link of `TARGET_DISK`: `sandbox.sh` gives it a serial, as real disks have, so udev links it by id. The
extra disks have none, so they are only linked by path."""
EXTRA_DISK = "/dev/vdb"
"""The VM's first extra disk (`Scenario.extra_disks`), which an install must leave alone."""
_TARGET_DISK_SIZE = "64G"
_EXTRA_DISK_SIZE = "4G"
"""Sizes `sandbox.sh` gives new disks, as `lsblk` shows them: they tell the disks apart."""

_DISK_NUMBER = "1"  # keystone init lists TARGET_DISK first

_GIT_DEFAULT_USERNAME = "test"
_GIT_DEFAULT_EMAIL = "test@localhost"

_COMMAND_TIMEOUT = 1800
"""Seconds a command in the VM may run: an install downloads and installs every package."""
_CLI_COLUMNS = 250
"""Terminal width keystone renders its errors with: over SSH without a terminal rich falls back to 80 columns and
wraps a message inside its panel, splitting what the tests look for, e.g. a long `/dev/disk/by-path` link."""

_MONITOR_TIMEOUT = 10
_SHUTDOWN_TIMEOUT = 120
_MONITOR_PROMPT = b"(qemu) "

_QCODES = {"\n": "ret"}
"""QEMU key names of the characters that aren't their own name (`sendkey a` types `a`)."""

_UNLOCK_TIMEOUT = 300
_RETYPE_INTERVAL = 10

_GRUB_STARTED = re.compile(r'starting Boot[0-9A-F]{4} "GRUB"')
"""What the UEFI firmware logs on the serial console as it hands over to GRUB, which logs nothing there itself."""

_GRUB_MENU_MARGIN = 20
"""Seconds to let GRUB's menu time out (5 s, Arch's default) before typing: in the menu, letters are commands (`e`
edits the entry, which stops the boot for good)."""

_RECAP_LINE = re.compile(r"^(?P<host>\S+)\s*:\s*ok=\d+\s+changed=(?P<changed>\d+)", re.MULTILINE)


class Firmware(StrEnum):
    """
    Boot firmware of the virtual machine.
    """

    UEFI = "uefi"
    BIOS = "bios"


# ----------------------
# Helpers
# ----------------------


def _read_until_prompt(monitor: socket.socket) -> bytes:
    """
    Read monitor output up to the next prompt.

    Args:
        monitor: Connected socket of QEMU's human monitor.

    Returns:
        bytes: Everything read, the prompt included.

    Raises:
        ConnectionError: If QEMU closes the connection before the prompt.
    """
    output = b""
    while not output.endswith(_MONITOR_PROMPT):
        chunk = monitor.recv(4096)
        if not chunk:
            raise ConnectionError("QEMU closed the monitor connection")
        output += chunk
    return output


def free_port() -> int:
    """
    Return a TCP port nothing listens on, for a VM's SSH forward.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def changed_tasks(install_output: str) -> dict[str, int]:
    """
    Return how many tasks each host changed, read from the last PLAY RECAP of `keystone install`'s output.

    Args:
        install_output: What `keystone install` printed.

    Returns:
        dict[str, int]: Changed tasks per inventory host, e.g. `{"iso": 0, "target": 0}`.

    Raises:
        AssertionError: If the output has no PLAY RECAP.
    """
    recap = install_output.rpartition("PLAY RECAP")[2]
    changed = {m["host"]: int(m["changed"]) for m in _RECAP_LINE.finditer(recap)}
    if not changed:
        raise AssertionError(f"No PLAY RECAP in the output:\n{install_output}")
    return changed


# ----------------------
# Scenario
# ----------------------


@dataclass(frozen=True)
class Scenario:
    """
    What a test configures in the system it installs: the answers it gives `keystone init`, and what `prepare` turns
    on or off in the generated repo (encryption, Wi-Fi, paru).

    The tests pass these values to the VM's steps and check the installed system against them. Timezone and keymap
    aren't keystone's defaults, so the checks can tell they were applied.
    """

    host: str = "vm"
    """Name of the host in the config repo (`keystone init --host`)."""
    hostname: str = ""
    """Answer to `init`'s hostname question: empty takes the default, the host name."""
    user: str = "alice"
    """The user `init` creates, who logs in to the installed system."""
    password: str = "keystone-test"
    """The user's password, which `sudo` asks for: a throwaway VM's, not a secret."""
    timezone: str = "Europe/Madrid"
    keymap: str = "es"
    encrypted: bool = False
    """Whether `prepare` turns LUKS encryption on: `install` then exports `luks_passphrase` and `boot_from_disk` types
    it."""
    luks_passphrase: str = "keystoneluks2026"
    """Typed at boot with sendkey, which sends keys, not characters: the initramfs maps them with `keymap`, so it only
    uses keys that are the same in `us` and `es` (lowercase letters and digits)."""
    wifi: bool = False
    """Whether `prepare` simulates a radio in the live system (`mac80211_hwsim`) and turns the Wi-Fi profile on, for
    `wifi_ssid`: `install` then exports `wifi_passphrase`."""
    wifi_ssid: str = "keystone-test"
    wifi_passphrase: str = "keystone-wifi-test"
    install_paru: bool = False
    """Whether `prepare` turns `packages.install_paru` on (`keystone init` leaves it off). It downloads paru from
    the AUR, so only the scenario that checks it does."""
    extra_disks: int = 0
    """Disks `prepare` attaches next to the target (`vdb`, `vdc`…), for checks that the install leaves them alone."""


# ----------------------
# VM driver
# ----------------------


@dataclass
class Sandbox:
    """
    One QEMU virtual machine, driven through `sandbox.sh` and QEMU's monitor, with everything it uses in `directory`.
    """

    _env: dict[str, str] = field(init=False, repr=False)
    directory: Path
    """The directory where all vm files (disk, cidata, logs) will live."""
    checkout: Path
    """The checkout the VM installs keystone from: its sandbox.sh drives the VM and shares it."""
    ssh_port: int
    user: str = "root"
    """Who `self.run()` logs in as: root on the live ISO, the installed system's user once it boots from disk."""
    sudo_password: str | None = None
    """Password `sudo` asks the installed system's user for; root on the ISO needs none."""

    def __post_init__(self) -> None:
        """
        Append the vars to the environment so `sandbox.sh` can read them.
        """
        self._env = {
            **os.environ,
            "SANDBOX_DIR": str(self.directory),
            "SANDBOX_ISO_DIR": str(_ISO_DIR),
            "SANDBOX_SSH_PORT": str(self.ssh_port),
        }

    @property
    def disk(self) -> Path:
        """
        The VM's virtual disk: several GB once a system is installed on it.
        """
        return self.directory / "arch.qcow2"

    @property
    def _pid_file(self) -> Path:
        """
        QEMU's pidfile, written by `sandbox.sh`.
        """
        return self.directory / "qemu.pid"

    @property
    def _install_log(self) -> Path:
        """
        Output of every `keystone install` run in this VM, kept for the diagnostics.
        """
        return self.directory / "install.log"

    @property
    def _monitor_socket(self) -> Path:
        """
        QEMU's human monitor socket, created by `sandbox.sh`.
        """
        return self.directory / "monitor.sock"

    @property
    def _serial_log(self) -> Path:
        """
        Firmware and bootloader output: the official ISO doesn't log to the serial console.
        """
        return self.directory / "serial.log"

    @property
    def _public_key(self) -> str:
        """
        The VM's SSH public key, generated by `sandbox.sh` on the first start.
        """
        return (self.directory / "id_ed25519.pub").read_text().strip()

    # ----------------------
    # Execution
    # ----------------------

    def _sandbox_sh(
        self, *args: str, timeout: int, stdin: str | None = None, check: bool = True, user: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        """
        Run `sandbox.sh` with this VM's environment, and return its result.

        Args:
            *args: Command and options of `sandbox.sh`, e.g. `"start", "--from", "cd"`.
            timeout: Seconds to wait for it.
            stdin: Text sent to its standard input.
            check: Fail with its output if it exits non-zero.
            user: User SSH logs in as, instead of `self.user`.

        Raises:
            AssertionError: If `check` is set and `sandbox.sh` exits non-zero.
        """
        env = {**self._env, "SANDBOX_SSH_USER": user or self.user}
        result = subprocess.run(
            [str(self.checkout / _SANDBOX_SCRIPT), *args],
            env=env,
            input=stdin or "",
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

        # Only raise error on non-zero rcs when check is True
        if check and result.returncode != 0:
            raise AssertionError(
                f"`sandbox.sh {' '.join(args)}` failed ({result.returncode}):\n--- stdout ---\n{result.stdout}\n"
                f"--- stderr ---\n{result.stderr}"
            )

        return result

    def start(
        self,
        source: str,
        firmware: Firmware,
        user: str = "root",
        extra_disks: int = 0,
        wait: bool = True,
    ) -> None:
        """
        Boot from the ISO (`cd`) or the installed disk (`disk`) and, with `wait`, wait until SSH answers as `user`.

        Args:
            source: `cd` or `disk`, passed to `sandbox.sh start --from`.
            firmware: Boot mode of the VM.
            user: User that SSH logs in as from now on: `root` on the ISO, the configured user on the installed system.
            extra_disks: Extra disks to make sure exist (`vdb`, `vdc`…). Existing ones stay attached on every start, so
                only the first start needs it.
            wait: Return once SSH answers, and cloud-init is done on the ISO.

        Raises:
            AssertionError: If `sandbox.sh start` fails, e.g. SSH doesn't answer in time, or, with `wait`, if the VM's
                disks aren't named as the tests expect (`TARGET_DISK`, then `EXTRA_DISK`…).
        """
        self.user = user
        self._sandbox_sh(
            "start",
            "--from",
            source,
            f"--{firmware}",
            *(["--wait"] if wait else []),
            *(["--extra-disks", str(extra_disks)] if extra_disks > 0 else []),
            timeout=600,
        )
        if wait:
            self._check_disks()

    def _check_disks(self) -> None:
        """
        Check that the VM's disks are named as the tests expect: `TARGET_DISK` first, then one per extra disk file.

        Raises:
            AssertionError: If the names or sizes differ, e.g. after QEMU or the kernel changed the order.
        """
        extra_disks = len(list(self.directory.glob("extra*.qcow2")))
        expected = [f"{TARGET_DISK} {_TARGET_DISK_SIZE}"] + [
            f"/dev/vd{chr(ord('b') + i)} {_EXTRA_DISK_SIZE}" for i in range(extra_disks)
        ]
        lsblk = self.run("lsblk --nodeps --noheadings --output PATH,SIZE /dev/vd?").stdout
        disks = [" ".join(line.split()) for line in lsblk.splitlines()]
        if disks != expected:
            raise AssertionError(f"The VM's disks are {disks}, expected {expected}: check the order in sandbox.sh")

    def stop(self) -> None:
        """
        Kill the VM at once, like pulling the plug. Does nothing if it isn't running.
        """
        self._sandbox_sh("stop", timeout=60)

    def graceful_stop(self, hibernate: bool = False) -> None:
        """
        Power off the system cleanly, or hibernate it, and wait for QEMU to exit.

        Needed before booting an installed disk: `stop` loses what the guest hasn't written to its disk yet (ext4
        delays writes), which leaves recently written files empty. Failing when QEMU doesn't exit also catches a
        hibernation the system refused, which would otherwise leave it running.

        Args:
            hibernate: Use `systemctl hibernate` instead of `systemctl poweroff`: the system writes its memory to swap
                before powering off.
        """
        shutdown_cmd = "hibernate" if hibernate else "poweroff"
        # The connection drops as the system goes down, so neither its exit code nor a timeout means anything
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.run(f"systemctl {shutdown_cmd}", sudo=True, check=False, timeout=30)
        deadline = time.monotonic() + _SHUTDOWN_TIMEOUT
        while self._qemu_running():
            if time.monotonic() > deadline:
                self.stop()
                raise AssertionError(f"The VM didn't power off within {_SHUTDOWN_TIMEOUT}s")
            time.sleep(1)

    def run(
        self,
        command: str,
        stdin: str | None = None,
        sudo: bool = False,
        check: bool = True,
        timeout: int = _COMMAND_TIMEOUT,
        user: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """
        Run a shell command in the VM over SSH (`sandbox.sh ssh`) and return its result.

        Args:
            command: Shell command, run by the remote user's shell.
            stdin: Text sent to the command's standard input.
            sudo: Run it as root through `sudo`, which reads `sudo_password` before `stdin`.
            check: Fail with the command's output if it exits non-zero.
            timeout: Seconds to wait for it.
            user: Log in as this user instead of `self.user`, with the VM's key, e.g. `root` to check root's own SSH
                access. Not combined with `sudo`.

        Raises:
            AssertionError: If `check` is set and the command exits non-zero.
        """
        if sudo and self.user != "root":
            # Raise error if sudo is invoked without a password
            if self.sudo_password is None:
                raise AssertionError("sudo needs the user's password: set sudo_password")

            command = f"sudo -S -p '' sh -c {shlex.quote(command)}"
            # Pass sudo password via stdin along with other optional stdin params
            stdin = f"{self.sudo_password}\n{stdin or ''}"

        return self._sandbox_sh("ssh", command, timeout=timeout, stdin=stdin, check=check, user=user)

    def _wait_for_serial(self, pattern: re.Pattern[str], deadline: float) -> None:
        """
        Wait until the VM writes a line matching `pattern` to its serial console.

        QEMU empties the serial log on every start, so only the current boot's output can match.

        Args:
            pattern: What to search the serial log for.
            deadline: The `time.monotonic()` value after which to give up.

        Raises:
            AssertionError: If nothing matches `pattern` before `deadline`.
        """
        while not pattern.search(self._serial_log.read_text(errors="replace")):
            if time.monotonic() > deadline:
                raise AssertionError(f"`{pattern.pattern}` didn't appear in the serial log in time")
            time.sleep(1)

    # ----------------------
    # LVM and LUKS
    # ----------------------

    def create_volume_group(self, vg: str, devices: list[str], lv: str, lv_size: str) -> None:
        """
        Create an LVM volume group with one logical volume, active, as the live ISO leaves the ones it finds at boot.

        Args:
            vg: Name of the volume group.
            devices: Devices that become its physical volumes, e.g. `["/dev/vdb2"]`; several to span disks.
            lv: Name of the logical volume, then at `/dev/<vg>/<lv>`.
            lv_size: Size of the logical volume, as `lvcreate -L` takes it, e.g. `500M`.

        Raises:
            AssertionError: If `vgcreate` or `lvcreate` fails.
        """
        self.run(f"vgcreate --yes {vg} {' '.join(devices)}", sudo=True)
        self.run(f"lvcreate --yes -n {lv} -L {lv_size} {vg}", sudo=True)

    def format_and_open_luks(self, device: str, mapping: str, passphrase: str) -> None:
        """
        Format a device as a LUKS container and open it.

        Args:
            device: Device to format, e.g. `/dev/vdb1`. Whatever it holds is lost.
            mapping: Name of the opened container, then at `/dev/mapper/<mapping>`.
            passphrase: Passphrase of the container.

        Raises:
            AssertionError: If `cryptsetup` fails to format or open it.
        """
        self.run(f"cryptsetup luksFormat --batch-mode {device} -", stdin=passphrase, sudo=True)
        self.run(f"cryptsetup open {device} {mapping} -", stdin=passphrase, sudo=True)

    # ----------------------
    # QEMU monitor
    # ----------------------

    def _qemu_running(self) -> bool:
        """
        Whether QEMU runs: it holds its pidfile while it runs and removes it on exit.
        """
        try:
            os.kill(int(self._pid_file.read_text()), 0)
        except (FileNotFoundError, ProcessLookupError, ValueError):
            return False
        return True

    def _monitor(self, command: str) -> str:
        """
        Run a QEMU monitor command and return its output.

        Args:
            command: Monitor command, e.g. `sendkey a`.

        Raises:
            OSError: If the monitor socket can't be reached, e.g. when the VM isn't running.
        """
        with socket.socket(socket.AF_UNIX) as monitor:
            monitor.settimeout(_MONITOR_TIMEOUT)
            monitor.connect(str(self._monitor_socket))
            _read_until_prompt(monitor)
            monitor.sendall(f"{command}\n".encode())
            return _read_until_prompt(monitor).decode(errors="replace")

    def _screendump(self, path: Path) -> None:
        """
        Save what the VM's screen shows as a PNG.

        Args:
            path: Where QEMU writes the image, on this machine.
        """
        self._monitor(f"screendump {path} -f png")

    def _type_text(self, text: str) -> None:
        """
        Type `text` on the VM's keyboard, e.g. a passphrase at a boot prompt.

        Only lowercase ASCII letters, digits and newlines: their keys are the same in the layouts the tests use.

        Args:
            text: What to type.

        Raises:
            ValueError: If `text` has any other character.
        """
        for char in text:
            if not ((char.isascii() and char.islower()) or char.isdigit() or char in _QCODES):
                raise ValueError(f"Can't type {char!r} with sendkey")
            self._monitor(f"sendkey {_QCODES.get(char, char)}")

    # ----------------------
    # Diagnostics
    # ----------------------

    def collect_diagnostics(self, destination: Path) -> None:
        """
        Save what helps find out why a test failed: the serial log, the install output, a screenshot and, if SSH
        still answers, the journal and the failed units. Each step is best effort, so one failing doesn't hide the
        others.

        Args:
            destination: Directory to save them in, created if missing.
        """
        destination.mkdir(parents=True, exist_ok=True)
        # Copy machine logs into artifact directory (`destination`)
        for log in (self._serial_log, self._install_log):
            if log.exists():
                (destination / log.name).write_bytes(log.read_bytes())
        # Dump the screen image or an error if could not be dumped
        try:
            self._screendump(destination / "screen.png")
        except OSError as e:
            (destination / "screen.error").write_text(f"{e}\n")
        # Run journal as sudo only if sudo password is passed or if user is root
        sudo = self.user == "root" or self.sudo_password is not None
        # Dump journal.log and failed-units.log in their corresponding artifacts file
        for name, command in (("journal.log", "journalctl -b --no-pager"), ("failed-units.log", "systemctl --failed")):
            try:
                result = self.run(command, sudo=sudo, check=False, timeout=60)
            except subprocess.TimeoutExpired as e:
                (destination / name).write_text(f"{e}\n")
                continue
            (destination / name).write_text(result.stdout + result.stderr)


# ----------------------
# Keystone steps and checks
# ----------------------


class KeystoneSandbox(Sandbox):
    """
    A `Sandbox` that runs keystone: the actions an integration test takes in it (install keystone, generate, edit and
    install the config repo, boot the installed disk) and the checks it makes on the result (`assert_system_running`,
    `device_chain`…).
    """

    # ----------------------
    # Actions
    # ----------------------

    def bootstrap(self) -> None:
        """
        Install keystone in the live system from `checkout`.
        """
        self.run(f"{_LIVE_SOURCE}/bootstrap.sh")

    def init_repo(self, scenario: Scenario, path: str = LIVE_REPO) -> subprocess.CompletedProcess[str]:
        """
        Run `keystone init --host <scenario.host>` in the live system, answering its prompts with `scenario`'s values,
        and return its result.

        Args:
            scenario: Answers to give, and the host to generate.
            path: Where to generate the config repo in the live system.
        """
        answers = [
            scenario.user,
            scenario.password,
            scenario.password,
            scenario.hostname,
            _DISK_NUMBER,
            scenario.timezone,
            scenario.keymap,
        ]
        return self.run(f"keystone init --host {scenario.host} {path}", stdin="\n".join(answers) + "\n", check=False)

    def commit(self, message: str, repo: str = LIVE_REPO) -> str:
        """
        Commit every change in the config repo, new files included, and return the new commit's SHA.

        Args:
            message: Commit message.
            repo: Path of the config repo in the VM.

        Raises:
            AssertionError: If `git commit` fails, e.g. when there is nothing to commit.
        """
        self.run(
            f"git -C {repo} add --all && "
            f"git -C {repo} -c user.name={_GIT_DEFAULT_USERNAME} -c user.email={_GIT_DEFAULT_EMAIL} "
            f"commit -qm {shlex.quote(message)}"
        )
        return self.run(f"git -C {repo} rev-parse HEAD").stdout.strip()

    def replace_in_file(self, path: str, old: str, new: str) -> None:
        """
        Replace the one occurrence of `old` in a file of the VM, failing if there isn't exactly one.

        Args:
            path: Path of the file in the VM.
            old: Text to replace, found exactly once.
            new: Text to put in its place.

        Raises:
            AssertionError: If `old` appears in the file zero or several times.
        """
        content = self.run(f"cat {shlex.quote(path)}").stdout
        count = content.count(old)
        if count != 1:
            raise AssertionError(f"Expected one {old!r} in {path}, found {count}")
        self.run(f"cat > {shlex.quote(path)}", stdin=content.replace(old, new))

    def enable_ssh(self, host: str) -> None:
        """
        Let the VM's key log in to the installed system as its user, in the config of `host`.

        Args:
            host: Host of the config repo whose config to change.
        """
        config_file = f"{LIVE_REPO}/hosts/{host}/config.yml"
        self.replace_in_file(config_file, "  ssh:\n    enabled: false", "  ssh:\n    enabled: true")
        self.replace_in_file(config_file, "    ssh_key: null", f'    ssh_key: "{self._public_key}"')

    def enable_root_ssh(self, host: str) -> None:
        """
        Let the VM's key log in to the installed system as root too (`permit_root_login: prohibit-password`), in the
        config of `host`.

        Args:
            host: Host of the config repo whose config to change.
        """
        config_file = f"{LIVE_REPO}/hosts/{host}/config.yml"
        self.replace_in_file(config_file, "permit_root_login: no", "permit_root_login: prohibit-password")
        self.replace_in_file(config_file, "    ssh_root_key: null", f'    ssh_root_key: "{self._public_key}"')

    def install(self, scenario: Scenario) -> subprocess.CompletedProcess[str]:
        """
        Run `keystone install --host <scenario.host>` on the generated repo without confirmation and return its result.

        The passphrases `scenario` turns on (LUKS, Wi-Fi) are sent on stdin and exported by the remote shell, never put
        on a command line.

        Args:
            scenario: Host to install, and the passphrases it needs.
        """
        env = {}
        if scenario.encrypted:
            env["KEYSTONE_LUKS_PASSPHRASE"] = scenario.luks_passphrase
        if scenario.wifi:
            env["KEYSTONE_WIFI_PSK"] = scenario.wifi_passphrase
        # SSH doesn't forward the environment, and a value on the command line would show in `ps` and in `run`'s error
        # message: send the values on stdin and let the remote shell read and export them
        reads = "".join(f"IFS= read -r {name} && export {name} && " for name in env)
        values = "".join(f"{value}\n" for value in env.values())
        result = self.run(
            f"{reads}COLUMNS={_CLI_COLUMNS} keystone install --host {scenario.host} --no-confirm {LIVE_REPO}",
            stdin=values,
            check=False,
        )
        with self._install_log.open("a") as log:
            log.write(f"{result.stdout}{result.stderr}\n")
        return result

    def boot_from_disk(self, firmware: Firmware, scenario: Scenario, hibernate: bool = False) -> None:
        """
        Power off whatever the VM runs (the live ISO or the installed system), boot the installed disk and wait until
        `scenario.user` can log in over SSH. From then on, `run` logs in as that user, and `sudo` reads
        `scenario.password`.

        When `scenario` is encrypted, type its LUKS passphrase at the boot prompt first.

        Args:
            firmware: The firmware to boot the disk with.
            scenario: The installed configuration: its user, password and LUKS passphrase.
            hibernate: Hibernate the installed system instead of powering it off, so that the boot resumes it.
        """
        self.graceful_stop(hibernate=hibernate)
        self.sudo_password = scenario.password
        self.start("disk", firmware, user=scenario.user, wait=not scenario.encrypted)
        if scenario.encrypted:
            self._unlock(scenario.luks_passphrase)

    def prepare(self, scenario: Scenario, firmware: Firmware) -> None:
        """
        Boot the live ISO, install keystone and generate the config repo for `scenario`, with SSH enabled for the VM's
        key and what `scenario` turns on or off: LUKS encryption, the Wi-Fi profile, paru, extra disks.

        Args:
            scenario: What to configure.
            firmware: Boot mode of the VM, which the install then targets.

        Raises:
            AssertionError: If `keystone init` fails.
        """
        self.start(source="cd", firmware=firmware, extra_disks=scenario.extra_disks)
        self.bootstrap()
        result = self.init_repo(scenario)
        assert result.returncode == 0, result.stdout + result.stderr
        self.enable_ssh(scenario.host)
        config_file = f"{LIVE_REPO}/hosts/{scenario.host}/config.yml"
        if scenario.encrypted:
            # Its comment tells it apart from the `enabled` of the other sections
            self.replace_in_file(
                config_file, "enabled: false # Optional - Default: false - Encrypts", "enabled: true # Encrypts"
            )
        if scenario.wifi:
            # `install` refuses Wi-Fi without a wireless interface, as on a machine without one: simulate a radio
            self.run("modprobe mac80211_hwsim radios=1")
            self.replace_in_file(config_file, "  wifi:\n    enabled: false", "  wifi:\n    enabled: true")
            # JSON is YAML: a quoted scalar for any SSID, quotes and backslashes included
            ssid = json.dumps(scenario.wifi_ssid, ensure_ascii=False)
            self.replace_in_file(config_file, "    ssid: null", f"    ssid: {ssid}")
        if scenario.install_paru:
            self.replace_in_file(config_file, "install_paru: false", "install_paru: true")

    def _unlock(self, passphrase: str) -> None:
        """
        Type the passphrase at the boot prompt until SSH answers.

        Nothing is typed until GRUB's menu has timed out, since letters are commands there. The prompt itself has no
        output to wait for, so the passphrase is typed again until the system is up; extra keys land in the console
        login, harmlessly.

        Args:
            passphrase: LUKS passphrase of the root container.

        Raises:
            AssertionError: If SSH doesn't answer within `_UNLOCK_TIMEOUT` seconds.
        """
        deadline = time.monotonic() + _UNLOCK_TIMEOUT
        self._wait_for_serial(_GRUB_STARTED, deadline)
        time.sleep(_GRUB_MENU_MARGIN)

        while True:
            self._type_text(f"{passphrase}\n")
            try:
                if self.run("true", check=False, timeout=_RETYPE_INTERVAL).returncode == 0:
                    return
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() > deadline:
                raise AssertionError(f"SSH didn't answer within {_UNLOCK_TIMEOUT}s of typing the passphrase")
            time.sleep(_RETYPE_INTERVAL)

    # ----------------------
    # Checks
    # ----------------------

    def assert_system_running(self) -> None:
        """
        Fail, listing the failed units, unless systemd has started every unit and none failed.
        """
        state = self.run("systemctl is-system-running --wait", check=False).stdout.strip()
        if state != "running":
            failed_units = self.run("systemctl --failed --no-legend").stdout
            raise AssertionError(f"The system is {state!r}. Failed units:\n{failed_units}")

    def mount_source(self, target: str) -> str:
        """
        Return the device mounted on `target`.

        Args:
            target: Mount point in the VM, e.g. `/home`.
        """
        return self.run(f"findmnt --noheadings --output SOURCE {target}").stdout.strip()

    def device_chain(self, device: str, column: str) -> list[str]:
        """
        Return a column of `lsblk` (e.g. `TYPE`, `SIZE`) for `device` and everything under it, down to the disk: an LV,
        then its LUKS container, then the partition, then the disk. Sizes are in bytes.

        `--list` keeps that order: in tree mode, without the NAME column to draw the tree in,
        lsblk lists the disk before the partition.

        Args:
            device: Device to start from, e.g. `/dev/mapper/vg0-lv_root`.
            column: `lsblk` column to return.
        """
        return self.run(f"lsblk --inverse --list --bytes --noheadings --output {column} {device}").stdout.split()

    def device_size(self, device: str) -> int:
        """
        Return the size of `device` in bytes.

        Args:
            device: Device in the VM, e.g. `/dev/vda2`.
        """
        return int(self.device_chain(device, "SIZE")[0])


type VmFactory = Callable[[str], AbstractContextManager[KeystoneSandbox]]
"""
What the `tests.integration.make_vm` fixture returns: given a name, a context manager
that yields a stopped `KeystoneSandbox`.
"""
