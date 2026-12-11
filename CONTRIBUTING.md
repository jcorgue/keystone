# Contributing

First off, thank you for considering contributing to our project! Your support and involvement are greatly appreciated.

## Table of Contents

- [Code of Conduct](#code-of-conduct)
- [How Can I Contribute?](#how-can-i-contribute)
    - [Reporting Bugs](#reporting-bugs)
    - [Suggesting Enhancements](#suggesting-enhancements)
    - [Submitting Pull Requests](#submitting-pull-requests)
- [Development Setup](#development-setup)
    - [Installing Poetry](#installing-poetry)
    - [Installing the Project](#installing-the-project)
    - [Pre-commit Hooks](#pre-commit-hooks)
    - [Running the Checks Manually](#running-the-checks-manually)
    - [Testing in a VM](#testing-in-a-vm)
    - [Running the Integration Tests](#running-the-integration-tests)
- [Architecture Decisions](#architecture-decisions)
- [Style Guides](#style-guides)
    - [Code Style](#code-style)
    - [Commit Messages](#commit-messages)
- [Additional Resources](#additional-resources)

## Code of Conduct

Please note that this project is released with a [Code of Conduct](CODE_OF_CONDUCT.md). By participating in this project, you agree to abide by its terms.

## How Can I Contribute?

### Reporting Bugs

If you discover a bug in the project, please check the [existing issues](https://github.com/jcorgue/keystone/issues) to see if it has already been reported. If not, you can create a new issue with the following details:

- **Title**: A concise summary of the bug.
- **Description**: Detailed information about the issue, including steps to reproduce, expected behavior, and any relevant logs or screenshots.

### Suggesting Enhancements

We welcome suggestions to improve the project. To propose an enhancement:

1. **Check Existing Issues**: Ensure the enhancement hasn't already been suggested.
2. **Open a New Issue**: Provide a clear and descriptive title and explain the enhancement in detail.

### Submitting Pull Requests

If you're ready to contribute code:

1. **Fork the Repository**: Click the "Fork" button at the top right of the repository page.
2. **Clone Your Fork**: Use `git clone` to clone your fork to your local machine.
3. **Create a Branch**: Use `git checkout -b feat/your-feature` (or `fix/your-fix`) to create a new branch.
4. **Make Your Changes**: Implement your feature or fix.
5. **Commit Your Changes**: Use descriptive commit messages (see [Commit Messages](#commit-messages)).
6. **Push to Your Fork**: Use `git push origin feat/your-feature`.
7. **Open a Pull Request**: Navigate to the original repository and click "New Pull Request." Provide a clear description of your changes.

## Development Setup

keystone requires **Python 3.12 or newer** and uses [Poetry](https://python-poetry.org/) to manage its virtual
environment, dependencies and development tools (Ruff, Pyright, pytest, ansible-lint, pre-commit). Every tool is pinned in
`poetry.lock` and run through `poetry run`, so you don't need to install any of them globally.

### Installing Poetry

Install Poetry once with the official installer (see the
[Poetry documentation](https://python-poetry.org/docs/#installation) for other methods):

```bash
curl -sSL https://install.python-poetry.org | python3 -
```

Check that it works with `poetry --version`.

### Installing the Project

From the root of your clone, create the virtual environment and install keystone with its development
dependencies:

```bash
poetry install
```

### Pre-commit Hooks

This project uses [pre-commit](https://pre-commit.com/) to enforce code quality automatically before each commit
and push. Setting it up is required before submitting any pull request. pre-commit is already installed in the
Poetry environment, so you only need to install the git hooks:

```bash
poetry run pre-commit install --install-hooks
```

Once installed, the following checks will run automatically:

| Stage      | Hook                                     | Description                                                          |
| ---------- | ---------------------------------------- | -------------------------------------------------------------------- |
| commit-msg | `conventional-pre-commit`                | Enforces the Conventional Commits format                             |
| commit-msg | `commit-subject-length`                  | Limits the commit subject to 50 characters, type prefix included     |
| commit-msg | `commit-subject-capitalized`             | Requires the subject to start with a capital letter after the type   |
| pre-commit | `trailing-whitespace`                    | Removes trailing whitespace                                          |
| pre-commit | `end-of-file-fixer`                      | Ensures files end with a newline                                     |
| pre-commit | `mixed-line-ending`                      | Normalizes line endings to LF                                        |
| pre-commit | `check-yaml` / `check-toml`              | Validates YAML and TOML syntax                                       |
| pre-commit | `check-merge-conflict`                   | Rejects leftover merge conflict markers                              |
| pre-commit | `check-added-large-files`                | Prevents large files from being committed                            |
| pre-commit | `detect-private-key`                     | Rejects private keys                                                 |
| pre-commit | `check-executables-have-shebangs`        | Checks that executable files have a shebang                          |
| pre-commit | `check-shebang-scripts-are-executable`   | Checks that scripts with a shebang are executable                    |
| pre-commit | `ruff-check` / `ruff-format`             | Lints (fixing what it can) and formats Python files                  |
| pre-commit | `pyright`                                | Type checks the whole project when a Python file changes             |
| pre-commit | `ansible-lint`                           | Lints the Ansible content in `keystone/ansible/`                     |
| pre-commit | `poetry-check`                           | Checks that `pyproject.toml` and `poetry.lock` are consistent        |
| pre-commit | `pytest-unit`                            | Runs the unit tests; fails under 90% coverage                        |
| pre-push   | `pytest-full`                            | Runs the full test suite, except the integration tests               |

### Running the Checks Manually

```bash
poetry run ruff check --fix . && poetry run ruff format .  # lint (fixing what it can) and format Python files
poetry run pyright  # type check keystone/ and tests/
poetry run pytest tests/unit  # unit tests with coverage (no real hardware needed)
poetry run ansible-lint keystone/ansible  # lint Ansible files
poetry run pre-commit run --all-files  # every pre-commit hook, on the whole repository (including ruff, pyright, pytest and ansible-lint)
```

### Testing in a VM

Changes that touch disks, boot or the chroot must be tested on a real install. `sandbox.sh` runs one in a QEMU
virtual machine booted from the official Arch ISO, with nothing to set up inside it.

**Requirements** on the host: KVM (`/dev/kvm`), QEMU, UEFI firmware, `xorriso`, OpenSSH and curl.

KVM requires hardware virtualization support (Intel VT-x or AMD-V) enabled in the host firmware. The `/dev/kvm`
device must be accessible to the executing user.

The rest are packages. On Arch:

```bash
sudo pacman -S --needed qemu-base edk2-ovmf libisoburn openssh curl
```

On Debian or Ubuntu: `qemu-system-x86 qemu-utils ovmf xorriso openssh-client curl`.

**What `sandbox.sh` does:**

- On first use it downloads the latest Arch ISO, checks its SHA-256 and caches it in `.test_environment/`. Later
  runs reuse it; `--refresh-iso` checks for a newer one.
- It configures the live system at boot with [cloud-init](https://cloudinit.readthedocs.io/) (the official ISO
  supports it). cloud-init:
  - authorizes an SSH key generated for the VM, so you can log in without a password;
  - mounts your checkout read-only on `/media/keystone`;
  - sets `KEYSTONE_SOURCE`, so `bootstrap.sh` installs your working tree instead of downloading `main`.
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

To change the config first, edit `~/keystone-config/hosts/vm/*.yml` and commit: `install` only accepts committed
config.

```bash
git -C ~/keystone-config -c user.name=test -c user.email=test@localhost commit -qam Config
```

**Boot the installed system:**

```bash
./sandbox.sh stop
./sandbox.sh start --from disk --uefi --wait  # same firmware as the install
```

To log in over SSH, enable it in `hosts/vm/system.yml` before installing, with the VM's public key:

```yaml
security:
  ssh:
    enabled: true
    ssh_key: "ssh-ed25519 AAAA..."  # contents of .test_environment/id_ed25519.pub
```

Then log in as the user you created with `init`: `SANDBOX_SSH_USER=<user> ./sandbox.sh ssh`. Without SSH, add
`--display` to `start` and open the console with a SPICE client (`remote-viewer spice://127.0.0.1:5900`).

**Other options** (`./sandbox.sh --help` lists them all):

- `--reset-disk` starts from an empty disk, and `--disk-size` sets the size of a new one.
- `./sandbox.sh ssh <command>` runs a single command in the VM.
- `SANDBOX_CORES` and `SANDBOX_MEM` size the VM (default 4 cores and 8G).
- To run several VMs at once, give each its own `SANDBOX_DIR` and `SANDBOX_SSH_PORT`. They share the cached ISO.

  ```bash
  SANDBOX_DIR=/tmp/vm-bios SANDBOX_SSH_PORT=2223 ./sandbox.sh start --from cd --bios --wait
  SANDBOX_DIR=/tmp/vm-bios SANDBOX_SSH_PORT=2223 ./sandbox.sh ssh
  ```

### Running the Integration Tests

The integration tests do the same automatically: in VMs driven by `sandbox.sh`, they run `keystone init` and
`keystone install` and check the installed system. They need the same host requirements, take about 30 minutes
in all, and use 8G of RAM per VM, so the default `pytest` run leaves them out. Run them before merging changes to
roles, disks or boot:

```bash
poetry run pytest -m integration --no-cov tests/integration                               # every scenario
poetry run pytest -m integration --no-cov tests/integration/test_lvm_layout.py -k uefi    # one of them
```

`--no-cov` is needed: the code under test runs in the VMs, so pytest's coverage would only measure the tests.

| Module | Scenario |
|--------|----------|
| `test_lvm_layout.py` | The default install (LVM, no encryption), in UEFI and in BIOS, then checks on the installed system (boot, user, locale, disks, `machine.yml`, working copy). The UEFI run also checks that a second install changes nothing. |
| `test_lvm_layout_encrypted.py` | The default install with encryption on (LVM on LUKS), unlocked at boot by typing the passphrase. |
| `test_standard_layout_encrypted.py` | The standard layout (no LVM) with LUKS and a separate `/var`: root unlocked by the passphrase, `/var` and `/home` by a keyfile through `/etc/crypttab`. Also checks that a second install changes nothing, and boots the system a second time. |
| `test_errors.py` | Errors reported on the ISO before any disk is touched. |

The VMs live in `.test_environment/integration/` (or `$KEYSTONE_IT_DIR`), emptied when a run starts. When a test
fails, its VM's diagnostics (serial log, install output, screenshot, journal) go to `artifacts/` in that
directory, or to `$KEYSTONE_IT_ARTIFACTS`, and its disk is kept. To look at the system yourself, boot it again:

```bash
SANDBOX_DIR=.test_environment/integration/install-uefi ./sandbox.sh start --from disk --uefi --wait
SANDBOX_DIR=.test_environment/integration/install-uefi SANDBOX_SSH_USER=alice ./sandbox.sh ssh
```

In CI, the `integration-tests` workflow runs them on demand (Actions → integration-tests → Run workflow) and on
PRs with the `integration-tests` label. Each scenario runs as its own job, and a failed one uploads its diagnostics
as an artifact.

To add a scenario, add a module whose fixture builds the VM with `make_vm` and the steps of `KeystoneSandbox` in
`tests/integration/sandbox.py` (`bootstrap`, `init_repo`, `install`, `boot_from_disk`…), and write each check as its
own test, using its shared checks (`assert_system_running`, `mount_source`, `device_chain`…).
`docs/development/architecture.md` § Integration tests explains how they work and the pitfalls already found.

## Architecture Decisions

Design decisions are recorded as Architecture Decision Records (ADRs) in [`docs/adr/`](docs/adr/README.md), one
file per decision. When code, comments or documentation mention `ADR-NNNN`, they refer to
`docs/adr/NNNN-<slug>.md` (e.g. `ADR-0001` is [`docs/adr/0001-two-lifecycles.md`](docs/adr/0001-two-lifecycles.md)).
The [ADR index](docs/adr/README.md) lists them all with their status.

Read the ADRs that touch the area you are changing before proposing a different approach. An accepted ADR is not
rewritten: to change a decision, write a new ADR that supersedes it.

## Style Guides

### Code style

This project follows [PEP 8](https://peps.python.org/pep-0008/) as the base coding standard,
enforced automatically by [Ruff](https://docs.astral.sh/ruff/) (configured in `pyproject.toml`, line length 120).
Ruff runs as a pre-commit hook, so most style issues are caught before committing. Ansible content must pass
[ansible-lint](https://docs.ansible.com/projects/lint/).

Type hints are required for all function signatures.

When adding comments, focus on explaining *why* the code does something rather than *what* it
does. The code itself should be clear enough to convey the what; comments are for capturing
intent, context, or non-obvious decisions that the code alone cannot express.

### Commit Messages

Commits follow [Conventional Commits](https://www.conventionalcommits.org/):

- **Subject**: `type(scope): Summary`, in the imperative mood ("Add feature", not "Added feature"), capitalized,
  without a trailing period and at most **50 characters** including the type and scope. Breaking changes add a `!`
  before the colon (`feat!: ...`, `feat(contract)!: ...`).
- **Scope** (optional): the one area the commit touches, in lowercase: a module (`plan`, `repo`, `contract`), an
  Ansible role (`base_system`) or another part of the project (`adr`, `bootstrap`). Leave it out when the change
  spans several areas or affects the whole project: `fix(repo): Resolve tags before branches`, but
  `style: Apply new ruff rules`.
- **Body** (optional): after a blank line, wrapped at 72 columns, explaining *what* changed and *why*. Reference the
  related issue (`Closes #18`, `Refs #43`).
- **One kind of change per commit**: documentation that accompanies a code change goes in its own `docs:` commit.
- **Type**: one of the following:

| Commit Type | Title                    | Description                                                                                                 |
| ----------- | ------------------------ | ----------------------------------------------------------------------------------------------------------- |
| `feat`      | Features                 | A new feature                                                                                               |
| `fix`       | Bug Fixes                | A bug fix                                                                                                   |
| `docs`      | Documentation            | Documentation only changes                                                                                  |
| `style`     | Styles                   | Changes that do not affect the meaning of the code (white-space, formatting, missing semi-colons, etc)      |
| `refactor`  | Code Refactoring         | A code change that neither fixes a bug nor adds a feature                                                   |
| `perf`      | Performance Improvements | A code change that improves performance                                                                     |
| `test`      | Tests                    | Adding missing tests or correcting existing tests                                                           |
| `build`     | Builds                   | Changes to packaging or dependencies (e.g. `pyproject.toml`, `poetry.lock`, `bootstrap.sh`)                 |
| `ci`        | Continuous Integrations  | Changes to the CI configuration and scripts (e.g. GitHub Actions workflows)                                 |
| `chore`     | Chores                   | Other changes that don't modify src or test files                                                           |
| `revert`    | Reverts                  | Reverts a previous commit                                                                                   |

## Additional Resources

- [GitHub Documentation](https://docs.github.com/)
