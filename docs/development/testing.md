# Testing in VMs

How to test keystone on real installs: by hand with `sandbox.sh`, and automatically with the integration tests.
`CONTRIBUTING.md` has the short version; this is the full one.

---

## Requirements

On the host:

- **KVM**: hardware virtualization support (Intel VT-x or AMD-V) enabled in the host firmware, with the `/dev/kvm`
  device accessible to the executing user. It doesn't come from a package.
- **QEMU, UEFI firmware, `xorriso`, OpenSSH and curl**. On Arch:

  ```bash
  sudo pacman -S --needed qemu-base edk2-ovmf libisoburn openssh curl
  ```

  On Debian or Ubuntu: `qemu-system-x86 qemu-utils ovmf xorriso openssh-client curl`.

## The sandbox VM

Changes that touch disks, boot or the chroot must be tested on a real install. `sandbox.sh` runs one in a QEMU
virtual machine booted from the official Arch ISO, with nothing to set up inside it.

**What `sandbox.sh` does:**

- On first use it downloads the latest Arch ISO, checks its SHA-256 and caches it in `.test_environment/`. Later
  runs reuse it; `--refresh-iso` checks for a newer one.
- It configures the live system at boot with [cloud-init](https://cloudinit.readthedocs.io/) (the official ISO
  supports it). cloud-init:
  - authorizes an SSH key generated for the VM, so you can log in without a password;
  - mounts your checkout read-only on `/media/keystone`;
  - sets `KEYSTONE_SOURCE=/media/keystone`, so `bootstrap.sh` installs your working tree instead of downloading
    `main`. It must be an absolute path: bootstrap.sh refuses a relative one.
- The virtual disk, the key and the logs live in `.test_environment/`, which is ignored by git.

**Install keystone in the VM:**

```bash
./sandbox.sh start --from cd --uefi --wait  # boot the ISO (or --bios) and wait until SSH answers
./sandbox.sh ssh                            # log in as root
```

Inside the VM, install your working tree, generate a config repo (it asks a few questions and commits it) and
install it:

```bash
/media/keystone/bootstrap.sh \
    && keystone init --host vm ~/keystone-config \
    && keystone install --host vm ~/keystone-config
```

To change the config first, edit `~/keystone-config/hosts/vm/config.yml` and commit: `install` only accepts committed
config.

```bash
git -C ~/keystone-config -c user.name=test -c user.email=test@localhost commit -qam Config
```

**Boot the installed system:**

```bash
./sandbox.sh stop
./sandbox.sh start --from disk --uefi --wait  # same firmware as the install
```

To log in over SSH, enable it in `hosts/vm/config.yml` before installing, with the VM's public key:

```yaml
security:
  ssh:
    enabled: true
    ssh_key: "ssh-ed25519 AAAA..."  # contents of .test_environment/id_ed25519.pub
```

Then log in as the user you created with `init`: `SANDBOX_SSH_USER=<user> ./sandbox.sh ssh`. To log in as root too,
also set `permit_root_login: prohibit-password` and `ssh_root_key` to the same key: `./sandbox.sh ssh` logs in as root
by default. Without SSH, add
`--display` to `start` and open the console with a SPICE client (`remote-viewer spice://127.0.0.1:5900`).

**Other options** (`./sandbox.sh --help` lists them all):

- `--reset-disk` starts from empty disks, and `--disk-size` sets the size of a new main disk (`vda`).
- The main disk has a serial, as real disks do, so udev links it as `/dev/disk/by-id/virtio-keystone-vda`, the path
  `keystone init` writes. The extra disks have none, so they are only linked in `/dev/disk/by-path`.
- `--extra-disks N` adds disks next to the main one (`vdb`, `vdc`…, up to 9), e.g. to check that an install leaves
  the other disks of the machine alone. They stay attached on every `start` until `--reset-disk`, so the installed
  system always finds the same disks.
- `./sandbox.sh ssh <command>` runs a single command in the VM.
- `SANDBOX_CORES` and `SANDBOX_MEM` size the VM (default 4 cores and 8G).
- To run several VMs at once, give each its own `SANDBOX_DIR` and `SANDBOX_SSH_PORT`. They share the cached ISO.

  ```bash
  SANDBOX_DIR=/tmp/vm-bios SANDBOX_SSH_PORT=2223 ./sandbox.sh start --from cd --bios --wait
  SANDBOX_DIR=/tmp/vm-bios SANDBOX_SSH_PORT=2223 ./sandbox.sh ssh
  ```

## Integration tests

The integration tests do the same automatically: in VMs driven by `sandbox.sh`, they run `keystone init` and
`keystone install` and check the installed system. They need the same host requirements, take about 30 minutes
in all, and use 8G of RAM per VM. They carry the `integration` marker, which the default `pytest` run deselects
(`addopts` in `pyproject.toml`), so neither the unit tests nor the pre-commit hooks boot a VM. Run them before
merging changes to roles, disks or boot:

```bash
poetry run pytest -m integration --no-cov tests/integration                               # every scenario
poetry run pytest -m integration --no-cov tests/integration/test_lvm_layout.py -k uefi    # one of them
```

`--no-cov` is needed: the code under test runs in the VMs, so pytest's coverage would only measure the tests.

A run tests your working tree as it was when its first VM was created, uncommitted changes and untracked files
included. From then on you can edit, commit or switch branches: it doesn't change what the VMs install.

| Module | Scenario |
|--------|----------|
| `test_lvm_layout.py` | The default install (LVM, no encryption), in UEFI and in BIOS, then checks on the installed system (boot, user, locale, the defaults `keystone init` generates, the disk named by its by-id link, disks, detected video drivers, `machine.yml`, working copy, the state file and its disk identifier). The UEFI run also checks that a second install changes nothing. The VM has an extra disk with an open LUKS container and a volume group, which the install must leave alone, and the target disk holds a previous volume group inside an open LUKS container, which it must remove and close. |
| `test_lvm_layout_encrypted.py` | The default install with encryption on (LVM on LUKS), unlocked at boot by typing the passphrase. |
| `test_standard_layout_encrypted.py` | Every non-default option in one VM. The standard layout (no LVM) with LUKS and a separate `/var`: root unlocked by the passphrase, `/var` and `/home` by a keyfile through `/etc/crypttab`. Also a root password, zsh, a domain, classic interface names, a Wi-Fi profile for an SSID that needs escaping and holds Jinja, which must stay literal (read back through NetworkManager), root SSH login with keys only, manual video drivers, extra packages and paru. Its config is split: the host imports a file, on top of `hosts/common`. Checks that a second install changes nothing, and boots the system a second time. |
| `test_errors.py` | Errors reported on the ISO before any disk is touched, including a volume group shared with another disk and a `vg_name` another disk already holds (the VM has an extra disk). Also checks that every package keystone picks by itself (base, GRUB, drivers, desktops, shells…) exists in the official repositories, most of which no scenario installs. |

The VMs live in `.test_environment/integration/` (or `$KEYSTONE_IT_DIR`), emptied when a run starts. When a test
fails, its VM's diagnostics (serial log, install output, screenshot, journal) go to `artifacts/` in that
directory, or to `$KEYSTONE_IT_ARTIFACTS`, and its disk is kept. To look at the system yourself, boot it again:

```bash
SANDBOX_DIR=.test_environment/integration/install-uefi ./sandbox.sh start --from disk --uefi --wait
SANDBOX_DIR=.test_environment/integration/install-uefi SANDBOX_SSH_USER=alice ./sandbox.sh ssh
```

In CI, the `integration-tests` workflow runs them on demand (Actions → integration-tests → Run workflow), on PRs to
`main` that change what an install runs (`keystone/`, `bootstrap.sh`, `PKGBUILD`, `sandbox.sh`, the dependencies or the
tests themselves), and every Monday, to catch breakage from Arch itself. Each scenario runs as its own job, and a failed
one uploads its diagnostics as an artifact.

The workflow's last job, `Integration results`, is a required check of the `main` ruleset: a PR can't merge until
every scenario passes. The workflow starts on every PR, and its first job checks the PR's files: on a PR that doesn't
change what an install runs, the scenarios are skipped and `Integration results` passes. Since the ruleset also
requires PRs to be up to date with `main`, updating a PR after another one merges runs the scenarios again. When Arch
itself breaks an install, every such PR fails until keystone is fixed; the maintainer can bypass the ruleset to merge
the fix.

To add a scenario, add a module whose fixture builds the VM with `make_vm` and the steps of `KeystoneSandbox` in
`tests/fixtures/sandbox.py` (`prepare`, `commit`, `install`, `boot_from_disk`…), and write each check as its
own test, using its shared checks (`assert_system_running`, `mount_source`, `device_chain`…).

Options `keystone init` generates with their default value are checked in `test_lvm_layout.py`; the others are
turned on in `test_standard_layout_encrypted.py`, so covering a new option rarely needs a new VM. paru is only built
there: it compiles from the AUR and slows every install that has it.

### What they don't cover

A VM can't reproduce everything a real machine has:

- **Connecting to a Wi-Fi network**, in either place keystone does it:
  - On the installed system, the tests check the NetworkManager profile, that NetworkManager loads it with the
    configured SSID and, with an interface simulated by `mac80211_hwsim`, that it can drive the interface. There is no access point, so no connection is made.
  - During `install`, on the live ISO, keystone joins the configured network only when the ISO has no internet
    (with `iwctl`). The VM always has internet through QEMU, so that step is always skipped: the name of iwd's
    profile is only covered by the unit tests.
- **GPU detection on real hardware.** The VM only has QEMU's GPU, so `auto` is only checked against it. The
  NVIDIA, AMD and Intel mappings are covered by the unit tests.
- **Desktop environments** (`desktop.environment`). They install fine in a VM, but download several GB: too slow for every
  run.
- **A non-default `ssh_port`.** The tests reach the VM through QEMU's forward to the guest's port 22.
- **The firmware's boot entries on a real machine.** The UEFI run checks the NVRAM entry in OVMF only.
- **Encryption under BIOS.** SeaBIOS logs nothing on the serial console, so the tests can't tell when to type the
  passphrase (see below): the encrypted scenarios boot in UEFI.

### How they work

- **One VM per scenario, many checks.** A module-scoped fixture installs once (per firmware in `test_lvm_layout.py`)
  and each check is its own test, so a failure names what broke without reinstalling for every check.
- **`sandbox.sh` is the only way to the VM.** `tests/fixtures/sandbox.py` wraps it in a keystone-agnostic
  `Sandbox`, which `KeystoneSandbox` extends with the scenario steps and checks. Each VM gets its own `SANDBOX_DIR`
  and SSH port under `.test_environment/integration/` (`$KEYSTONE_IT_DIR`). Not under pytest's temporary
  directory: it is often a tmpfs, and an installed disk takes several GB there.
- **Every VM installs the same copy of the working tree.** `sandbox.sh` shares the directory it lives in with the VM,
  which reads it live, so a change made during a run would reach some VMs and not others. The session-scoped
  `checkout` fixture copies the files git doesn't ignore to pytest's temporary directory, and each VM is driven by the
  `sandbox.sh` of that copy. By hand, `./sandbox.sh start` shares your checkout itself.
- **The live system is driven over SSH** (cloud-init sets it up). `keystone init` gets its answers on stdin. The
  installed system enables `security.ssh` with the VM's key, and checks needing root go through `sudo -S` with
  the user's password, which also proves the hash `init` generated. The encrypted standard scenario also lets root
  in with the same key (`enable_root_ssh`), and `run(..., user="root")` logs in as root to check it.
- **QEMU's monitor** (`monitor.sock`) takes screenshots for the diagnostics and types the LUKS passphrase at boot
  (`sendkey`). Typing waits for the line OVMF logs on the serial console as it hands over to GRUB. SeaBIOS logs
  nothing there, so the encrypted scenarios boot in UEFI. QEMU empties the serial log on every start, so each boot
  waits for its own line.
- **On failure**, the serial log, the install output, a screenshot and, if SSH answers, the journal go to
  `$KEYSTONE_IT_ARTIFACTS` (CI uploads them), and the VM's disk is kept to boot it again with `sandbox.sh`.

### Pitfalls

Each of these already broke a run once:

- **Shut the VM down cleanly before booting the installed disk** (`Sandbox.graceful_stop`). `sandbox.sh stop` kills
  QEMU, and what ext4 hasn't written yet is lost: recently written files come back empty, and systemd treats an
  empty unit file as masked.
- **`sendkey` sends keys, not characters.** The initramfs maps them with the configured `KEYMAP`, so typed text
  only uses keys that are the same in every layout the tests use (lowercase letters and digits).
- **Nothing may be typed while GRUB shows its menu**, where `e` and `c` are commands. GRUB logs nothing to the
  serial console; the tests wait for the firmware's "starting … GRUB" line and let the menu time out.
- **Error messages go to stderr**, prompts to stdout.
