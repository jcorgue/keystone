# Architecture

How keystone is built and why. Decisions referenced as `ADR-NNNN` are in [docs/adr/](../adr/README.md).

> The project is in transition from a one-shot installer to an `install` + `apply` model (ADR-0001).
> Sections marked **(target)** describe where it is going, not what the code does today.
> The [GitHub Project](https://github.com/users/jcorgue/projects/7) tracks the gap.

---

## One artifact

keystone is one installable Python package. The Ansible content (`keystone/ansible/`) is **package data**,
versioned and shipped with the Python code and resolved at runtime with `importlib.resources`. There is no
separate Ansible repository.

On an installed system that package lives in a self-contained Arch package built from the `PKGBUILD` at the repo
root (ADR-0010): its own Python interpreter and a virtualenv with the exact versions of `poetry.lock`, under
`/usr/lib/keystone`, with `/usr/bin/keystone` linking to it. On the live ISO, `bootstrap.sh` builds the same package
and extracts it into `/tmp` (see [bootstrap.sh](#bootstrapsh)). makepkg builds it from the tree it runs in; a test
keeps its `pkgver` equal to the version in `pyproject.toml`.

keystone depends on `ansible-core`, not on the `ansible` bundle, and on exactly the collections it uses, pinned in
`requirements.yml`. The package installs them in `ansible-collections/` next to its virtualenv (`sys.prefix`), and
`runner.py` sets `ANSIBLE_COLLECTIONS_PATH` to that directory alone, without scanning `sys.path`
(`ANSIBLE_COLLECTIONS_SCAN_SYS_PATH=False`): collections in root's `~/.ansible` or elsewhere on the system can't change
what keystone runs. The PKGBUILD downloads the same versions as tarballs checked against its `b2sums`, and a test keeps
them equal to `requirements.yml`, which ansible-lint installs for itself.

Python decides **what** to do (validation, planning, diffing); Ansible does it.

```
config repo ──► loader (read) ──► contract (validate) ──► plan (compute) ──► runner ──► ansible-runner ──► roles
                                       │                       │
                                       └───────► probe ◄───────┘
                                        (read-only live-system queries)
```

| Module | Responsibility |
|--------|----------------|
| `contract.py` | Pydantic models for the config, `Annotated` field types, schema + semantic validation |
| `loader.py` | From the files of a config repo to validated models: the repo layout, reading the YAML, and which file each error belongs to |
| `probe.py` | Read-only live-system queries (disks, locale, timezone, keymap, GPUs, pacman, environment variables). The only module that reads the environment. Never imports the models |
| `repo.py` | Where the config repo comes from: local working tree or a temporary clone at a ref, and the committed-config check. The only module that runs git (it passes the environment through to git, but reads nothing from it) |
| `scaffold.py` | Renders the templates in `templates/` into a new config repo and commits it (`keystone init`), or writes only the manifest in an existing one (`--manifest-only`); hashes the password |
| `plan.py` | Turns a validated config into the concrete variables Ansible needs (partition table, mounts, LVM, LUKS, hooks, packages), grouped by the role or play that reads them |
| `runner.py` | The **only** module that touches `ansible-runner` |
| `state.py` | The state file, `/var/lib/keystone/state.json`: its models, how a run's generation is added, and its atomic write and versioned read (see [State](#state-target)) |
| `exceptions.py` | Exceptions carrying structured data and an `exit_code`; they never terminate the process |
| `cli/` | Typer app, one module per subcommand; renders exceptions; owns process exit |

Dependencies run one way: `cli → plan → contract → probe`, plus `cli → loader → contract`, `cli → repo`, `cli →
scaffold → loader, contract, repo`, and `cli → state` and `plan → state`. `contract` never imports `loader`. `probe`
and `repo` import nothing from keystone except `exceptions`; `state` imports only `exceptions` and the version, so a
state is never validated against today's config rules.

---

## Config contract

Defined entirely by the Pydantic models in `contract.py`. Anything that writes a config (`keystone init`)
and anything that reads it use the same models, so they can't drift.

The manifest has one root model, and the config of a host two (ADR-0002, ADR-0003):

| Model | Validates | Holds |
|-------|------|-------|
| `RepoManifest` | `keystone.yml` | Schema version and keystone requirement (see [Versioning](#versioning)) |
| `InstallSpec` | The host's config, its `storage` section | `storage`: disk, layout, partitions, LVM names, encryption |
| `SystemSpec` | The host's config, everything else | `network`, `system` (user, locale, time region, keymap), `security`, `packages`, `desktop` |

A setting belongs in `InstallSpec` when keystone can't converge it on a running system, not because it is
destructive: `apply` refuses to run when that part of the config differs from the snapshot taken at install time
(ADR-0003), so the only way to change it is a reinstall. Destructive steps in the rest (removals) go through `apply`'s
plan-and-confirm gate instead.

Every model inherits from `_StrictModel` (`extra="forbid"`): an unknown key fails validation at its location instead
of being ignored, which catches typos and keys placed in the wrong section. `Plan` takes an `InstallSpec` and a
`SystemSpec`.

### Repo loading

`loader.load_host_config(repo, host)` is the only entry point the commands use. It loads and checks the manifest
first, so a repo written for another keystone fails on its requirements, not on a confusing schema error. The host must
be one of the directories listed under `hosts/` (but `common`), never a path joined blindly, so `--host ../x` can't
escape the repo.

Then it reads the host's config, which is one, in as many files as the user likes (ADR-0002):

1. **Read** `hosts/<host>/config.yml` and every file under its `imports:`, and the same for `hosts/common` if it exists.
   The data of each file is kept apart, by its resolved path.
2. **Combine** the files of each into one config, and then the host's over `common`'s. Sections are combined key by key
   and lists add up. A single value in two files of the same host is an error; between the host and `common`, the host
   wins.
3. **Split** the result: the fields of `InstallSpec` go to it, and anything else to `SystemSpec`, so a misspelled section
   is rejected instead of lost.
4. **Validate** both, and report every error under the file it comes from. That file is looked up afterwards, in the data
   kept in the first step, so combining doesn't have to track where each value comes from. A missing key is reported in
   the file that has its section, or in the host's `config.yml`; an element of a list, in the file that has it and with
   its index there, not the one in the combined list.

`load_spec_file(path, model)` reads the files that stand on their own, without imports, such as the manifest.

### Templates and `keystone init`

The documented repo format lives only in [keystone/templates/](../../keystone/templates): the manifest and a host's
`config.yml`, every field with its comment. `keystone init [path] [--host <h>]` fills them in
(`scaffold.py`, `string.Template`; every value is written as a YAML scalar, so `no` or `1234` stay strings):

- **Asks** user, password (twice, hidden), hostname (default `--host`; without it, the host is named after the answer), disk, timezone and keymap; each answer is
  checked with the contract's types or probes as it is given, and asked again with the reason. The disk is always
  picked from a numbered list, even if there is only one, because install erases it.
- **Detects** the disks, the current timezone and keymap (offered as defaults; on the ISO `loadkeys` leaves no
  trace, so the keymap default is `us`) and whether keystone can pick the GPU drivers (`auto`, else `none`).
- **Fixed defaults**: LVM, boot 512 MiB, swap 8 GiB, root 40 GiB, home `100%FREE`. Encryption and Wi-Fi are off:
  their secrets only come from environment variables, so the user turns them on by hand and exports the variable
  before `install`.
- The password is hashed in-process with passlib (SHA-512 crypt); the plaintext never reaches a file, a command
  line or another process.
- The repo is built in a temporary directory (next to `path`, or inside it if it exists), loaded back with
  `load_host_config(schema_only=True)` (a template can't drift from the models), committed by keystone on `main`
  (`repo.init_repo`: no user identity, signing or hooks) and only then moved to `path`. A failure or Ctrl+C before that
  leaves no repo behind.
- An existing directory is filled, never replaced, so `keystone init .` works. A `path` with content, or where nothing
  can be created, is refused before any question.
- On the live ISO the repo is also validated against the machine; a mismatch (a disk too small for the template)
  is a warning, since the repo can be edited and committed before `install`.

`keystone init --manifest-only [path]` writes only `keystone.yml`, the same one a new repo gets, in an existing directory
(the current one by default). It is for the repos `init` didn't create: keystone knows the values of the manifest better
than the user. It asks nothing, refuses a directory that already has a manifest and doesn't commit, as the repo is the
user's. The error for a repo without a manifest names this command, without a path: with a URL or `--ref`, the directory
keystone read is a temporary clone.

`repo.checkout(source, ref)` decides which directory `load_host_config` reads. `install` and `validate` take the same
`<repo>` and `--ref`:

| `<repo>` | Without `--ref` | With `--ref <branch\|tag\|commit>` |
|----------|-----------------|------------------------------------|
| Local path | The working tree, as it is | A temporary clone at that ref |
| `https://` URL | A temporary clone at the default branch | A temporary clone at that ref |

- **Refs.** Branches, tags (the way to pin a version of the config: `--ref v1.0.1`) and commits, full or
  abbreviated. A fresh clone resolves `<ref>` first (tags, commits, the default branch), then `origin/<ref>` (the
  other branches); a tag wins over a branch with the same name, as in git. The clone lives in a temporary directory
  and is removed as soon as the specs are loaded: the `Plan` carries everything the run needs.
- **URLs.** `https://` only: SSH would need keys on the ISO. Any `<scheme>://` and git's scp-like syntax
  (`git@github.com:me/config.git`) count as URLs, so they get this error instead of being read as a path that doesn't
  exist. A URL with credentials (`https://user:token@…`) is rejected, because they would end up on git's command line
  and in logs, and the error never repeats it. git runs with `GIT_TERMINAL_PROMPT=0`, so a private repo fails instead of
  waiting for a password. Private repos are not supported yet (ADR-0008, Later).
- **Committed config.** A clone is one commit by construction. A local working tree is not, so `install` without
  `--ref` also requires a git working tree with no uncommitted changes under `keystone.yml` and `hosts/`, ignored
  and untracked files included (ADR-0002, ADR-0009). Other files in the repo (README, `.gitignore`) don't matter.
  `validate` doesn't check it, so a change can be validated before committing it.
- **`safe.directory`.** git refuses a repo owned by another user (e.g. a 9p mount in the sandbox VM) with "dubious
  ownership": a repo's own `.git/config` can run commands. keystone shows git's message and doesn't bypass it: add
  the path to `safe.directory` if the repo is trusted.

Every git call lives in `repo.py`; `probe.py` stays read-only queries of the live system.

### Conventions

- **Sizes** are `"<int> MiB|GiB"` (e.g. `"512 MiB"`). IEC binary units only — `MB`/`GB` are ambiguous between
  decimal and 1024-based, and `lsblk`/`parted` report binary.
- **Partition sizes have no schema defaults**: `boot` and `root` are required, and without a size `swap`, `var` and
  `home` get no partition. Partitioning is the most destructive choice in the config, so the contract never makes
  up a size. `init` doesn't ask for them yet: it writes the fixed sizes above into `config.yml`, where the user
  sees them before installing.
- **`"100%FREE"`** means "all remaining space". At most one partition may use it; validation checks the
  remainder still clears that partition's minimum.
- **Logical volume names** in `storage.lvm_config` must be distinct after defaults are applied. The volume
  group (`vg_name`) can share a name with a logical volume.
- **`boot` is mandatory** (min 512 MiB) for UEFI and BIOS. The user picks only the size; partition type, flags
  and filesystem are derived from the detected boot mode.
- **Passwords** are SHA-512 crypt hashes only (`$6$...`). Plaintext is rejected.
- **LUKS and Wi-Fi passphrases** come from environment variables. **(target)** Every secret, password hashes included, is
  encrypted in the repo and referred to by name (ADR-0005).
- **`packages.extra`** and manual **`packages.video_drivers.packages`** must resolve in the official
  repositories. Semantic validation checks them with `pacman -Sp` (packages, groups and providers) before any
  disk is touched. It needs the sync databases, which `bootstrap.sh` downloads on the ISO; pacman runs first, so a
  machine without pacman is told so rather than told to download them.
- **Volume groups:** in every layout, no volume group may span the target disk and another one: wiping the target
  would destroy it, with the data it keeps on the other disks. A volume group only on the target disk is fine, the
  install wipes it. In the LVM layout, **`lvm_config.vg_name`** must also not name a volume group with a physical
  volume on another disk: two volume groups with one name can't be active at once. Semantic validation lists the
  volume groups with `pvs`, which needs root: without it, validation fails (`VolumeGroupsUnreadable`) instead of
  skipping the check. Outside the ISO, run `keystone validate` with `sudo` or `--schema-only`.

Semantic checks never take a probe that couldn't look for "nothing there". When a command a probe runs (`lsblk`,
`pvs`, `localectl`, `iw`, `pacman`, `lspci`) is missing or fails, the check can't be made, and what happens depends on
the command:

- `install` stops with the `ProbeFailed` (exit codes 100-109): `ProbeToolMissing` names the package to install,
  `VolumeGroupsUnreadable` asks for root, `PackageDatabasesMissing` asks for `pacman -Sy`. It must not touch a disk
  without every check.
- `validate` skips that check with a `CheckSkipped` warning carrying the failure, and checks the rest of the config.
  It runs anywhere, often outside the ISO, without root or on another distribution, where some probes can't run.

`validate` asks for it with `warn_unchecked` in the validation context, next to `schema_only`; every check that runs a
probe goes through `_skip_check`, which warns or raises, and returns right after it.

### Two-pass validation, one call

The pass is selected by Pydantic's validation context, which propagates into nested models:

```python
SystemSpec.model_validate(data)  # full: schema + live-system checks
SystemSpec.model_validate(data, context={"schema_only": True})  # schema only: CI, no real hardware
```

No context means **full** validation. Semantic checks live on the model that owns the data and call `probe.py`.
Every check that depends on the running machine — including environment variables — must honour `schema_only`.

### Versioning

A config that works keeps working, and keeps meaning the same, after keystone is updated (ADR-0016). A config repo
declares two requirements in its manifest, `<repo>/keystone.yml` (ADR-0002, ADR-0006), and keystone refuses a repo that
doesn't meet them. `RepoManifest` validates the format and `check_manifest` the requirements, keystone version first.
`load_host_config` checks the manifest before reading any host file.

```yaml
schema_version: 1   # format the repo is written in
keystone: ">=0.3"   # PEP 440 specifier: the first keystone version with everything the repo uses
```

- **`keystone`** is a minimum. It accepts any non-empty PEP 440 specifier, but an upper bound or an exact version
  (`==0.3.2`) refuses the repo after an update, since keystone is updated with the system (AUR). Users raise it by hand
  when they rely on a newer feature. If the installed version is too old, the error says to update keystone; if it is
  too new, to change the requirement. `keystone --version` shows the installed version and the config schema it writes.
- **`schema_version`** is an integer that goes up when a config that works today would stop being valid or mean
  something else: a renamed or removed field or value, a changed default, a new required field, or rejecting something
  that used to work. The table in ADR-0016 has every case. It only changes through a migration.
- **A new optional field doesn't need a new schema**, but its default must leave the system as it was before the field
  existed. What keystone recommends for new machines goes in the templates, written out, never in a default.
- **An unknown field is an error**, that says it may be a typo or need a newer keystone than the installed one.
- The code holds the current schema (`CONFIG_SCHEMA_VERSION`, what `keystone init` writes) and the ones it reads
  (`_SUPPORTED_SCHEMA_VERSIONS`), next to the models. A schema bump changes them in the same commit as the models,
  is a breaking change (`feat!:`) and is recorded in the CHANGELOG.
- `tests/fixtures/data/schema-1/` has a config with only what the schema requires, and the whole result it must give.
  `test_schema_1_keeps_its_meaning` compares them, so a changed default or a new field fails until someone decides what
  it means for existing configs. Every schema gets its own sample.
- The manifest is generated by `keystone init`, never by `apply`: the repo is a read-only mirror on the machine
  (ADR-0008).
- **(target)** Old schemas are converted in memory and applied as usual, with a warning, for as long as the major
  version lasts, and `keystone migrate` rewrites the repo in the current one
  ([#162](https://github.com/jcorgue/keystone/issues/162)).

---

## Execution contexts

An Arch install runs in two places; `apply` adds a third. **(target)** The same system roles serve all
contexts that touch the installed system; only the connection changes.

| Context | Host | Connection | Roles | When |
|---------|------|-----------|-------|------|
| Live ISO | `iso` | `local` | `setup_disks`, `pacstrap` | `install` only |
| Target via chroot | `target` | `community.general.chroot` (`arch-chroot`) | system roles | `install` |
| Target, booted | `target` | `local` | system roles | `apply` |

`runner.py` builds the inventory for each lifecycle (`_inventory`), so the plays pick a host, never a context:
`install` has `iso` and a chrooted `target`, `apply` only a local `target`. Without an `iso` host, the ISO plays
match nothing and Ansible skips them. The lifecycle also reaches Ansible as `keystone_lifecycle`.

Consequences for system roles:

- Write to real paths (`/etc/hostname`), never `{{ system_root }}/etc/hostname`, and never shell out through
  `arch-chroot` themselves. The connection plugin does the chroot.
- `arch-chroot` (not plain `chroot`) is required: it sets up `/dev`, `/proc`, `/sys` bind mounts and
  `resolv.conf`.
- `/tmp` is ephemeral **per task**: `arch-chroot` mounts a fresh tmpfs on `/tmp` on every invocation, and the
  connection invokes it once per task. A file one task writes to `/tmp` is gone in the next. Pass data through
  `register` or a persistent path.
- Hardware detection (`probe.py`) runs on the machine being configured. On the ISO that's the same hardware as
  the target, so the result is valid for both.
- Handlers run at the end of the play, and the system roles share one play. A role whose handlers the next roles
  rely on flushes them at its end (`meta: flush_handlers`). None does today: the locale, NetworkManager, the display
  manager and the initramfs are all ready once the play ends.
- **(target)** On a running system, `apply` starts and restarts what doesn't interrupt the user and says what needs a
  reboot; each role decides for its service (ADR-0015).

`site.yml` runs five plays in order:

1. A guard on `iso` that stops the whole run (`any_errors_fatal`) unless `keystone_lifecycle` is `install`. Only a
   wrong inventory can trip it, so its message asks the user to report a keystone bug (`keystone_issues_url`, from
   `__issues_url__` in `keystone/__version__.py`, the URL the CLI shows for unexpected errors). Tagged `always`,
   so `install --from` and `--skip-role` never skip it.
2. The live ISO's network.
3. The ISO-only roles.
4. The system roles on `target`.
5. "Finalize the installation" back on the ISO, for what needs both the ISO and the installed system: keystone itself
   (see [bootstrap.sh](#bootstrapsh)) and the working copy (below). It ends by flushing the target disk: the target stays mounted until the ISO reboots, and a hard
   power-off before that would lose the writes still in the page cache.

### Roles

Roles follow the config, except where there is no config to follow:

- **Each section of the config but `storage` has one role**, named after it: `system`, `network`, `packages`, `desktop`,
  `security`. These are the system roles, the ones `apply` runs. A new setting goes in the role of its section, and
  someone reading the config knows which role to look at. A section that grows a lot may split its role into more
  task files, or into a role of its own.
- **Installing and booting have roles named for what they do**: `setup_disks` and `pacstrap` on the ISO, `boot` on
  the target (GRUB, kernel parameters, the `mkinitcpio` hooks). They aren't user configuration: they derive from
  `storage`, the firmware or the command line, and need no declaration of their own.

The system play runs `system` → `network` → `packages` → `desktop` → `security` → `boot`. `system` comes first
because `packages` (paru is built as the user) and `security` (`authorized_keys` is theirs) need the user; `packages`
before `desktop`, for the drivers; `boot` last, so that `grub-mkconfig` sees every kernel the other roles installed.

Each role has one tag, its name, set in `site.yml` and inherited by all its tasks: `install --from` and
`--skip-role` take the roles in this order. The guard play is tagged `always`, so no filter skips it. There are no
other tags: a tag no CLI flag reads is a contract nobody checks. A partial `apply` would also contradict the model,
since the plan would show changes the run doesn't make. If one is ever needed, its unit is a section of
the config, which the role tags already cover.

**(target)** `apply` requires root and applies two scopes: the system, then the user's own configuration, which runs as
that user (the `home` section, ADR-0017). `keystone apply-user` applies the user scope alone, without root; it isn't a
partial `apply`, because its plan shows exactly what it runs (ADR-0013). Every role today belongs to the system scope.

When an install fails, `runner.py` records the first failed task that isn't ignored from ansible-runner's events
(`PlaybookResult.failed_role`, `failed_task`), and `install` prints the `--from` command that resumes from that role.

---

## State **(target)**

`/var/lib/keystone/state.json` holds what keystone did. Which repo, ref and host the machine follows lives in
`/etc/keystone/machine.yml`, and the local clone is a read-only mirror in `/var/lib/keystone/repo/`: a fixed path,
written by root, readable by everyone, always at the last commit the system applied (ADR-0008). The repo it
clones may be a URL or a local working copy: after an install from a local repo it is `/home/<user>/keystone-config`
(ADR-0009). `install` doesn't seed the mirror: the first `apply` clones it.

`machine.yml` is written today (`MachineConfig` in `contract.py`). Python renders it and passes it to Ansible
as `keystone.machine_file`; the `pacstrap` role only copies it into place (root, `0644`). The fields record
what `install` was given:

- `repo`: a URL exactly as given. A local repo is on the live ISO and gone after reboot, so `install` clones it
  to the target as the user's working copy, `/home/<user>/keystone-config` or `--clone-to`, and `repo` points
  there. Python passes `keystone.working_copy` (source as an absolute path, dest = `repo`, version = `ref`) only
  for a local repo; the last play of `site.yml` ("Finalize the installation") clones it ISO-side with
  `ansible.builtin.git` (the chroot can't see the ISO), after the user exists, then sets the user as owner from
  inside the chroot. The clone keeps the full history and all branches. Its `origin` still points to the ISO path:
  removing it would drop the branches never checked out, and keystone never uses the working copy's remotes.
- `ref`: `--ref` as given. Without it, the branch that HEAD of the checkout was on (the default branch of a URL,
  the current branch of a local working tree), or its full commit if HEAD was detached.
- `host`: `--host`.

`yaml.safe_dump` quotes any ref that YAML would read as another type, such as a short commit like `1234567`, so
the file always loads back into the model.

The state file is defined by the models in `state.py` and decided in ADR-0011 (what it holds, when it is written,
how it is versioned) and ADR-0012 (how the disk is identified). keystone manages machines it installed from scratch:
`install` writes the first state, and `apply` refuses to run without one.

```jsonc
{
  "state_version": 1,
  "install": {
    "snapshot": { "storage": { /* InstallSpec.snapshot() */ } },
    "disk": { "ptuuid": "5f3c9a1e-…", "stable_path": "/dev/disk/by-id/nvme-…" },
    "user": "alice"
  },
  "generations": [
    {
      "number": 1,
      "commit": "<sha of the config repo>",
      "keystone_version": "0.1.0",
      "applied_at": "2026-12-20T10:00:00Z",
      "managed": { "packages": ["openssh", "zsh"], "services": ["sshd"], "authorized_keys": [], "files": [] }
    }
  ]
}
```

- **`install`** is decided once and never changes. `InstallSpec.snapshot()` is the install config as plain JSON data,
  without what doesn't shape the installed system (`storage.disk`, the passphrase's variable, `lvm_config` outside
  LVM); it is compared as data, never validated back. The disk is identified by its partition table identifier,
  read with `probe.disk_ptuuid` once the run has succeeded (a disk without one raises `InstalledDiskUnidentified`
  and nothing is written); `stable_path`, its by-id or by-path link or `storage.disk` when it has neither, only names
  it in messages. `user` is the account `install` created: `apply` refuses another `system.user.name`.
- **`managed`** is `Plan.managed`: what the run applies because the config declares it, built from the same values
  the playbook gets, so `apply` can remove what the config drops (ADR-0004). What every system gets (base packages,
  GRUB, NetworkManager) is left out. `Managed` sorts its lists and drops duplicates, so equal sets compare equal.
- **Generations** go oldest first and the last 20 are kept; `number` keeps counting. `commit` is always the full
  commit the run applied (`repo.head_commit`), even when the machine follows a branch. A run whose commit and
  `managed` equal the last generation's (`State.is_unchanged`) adds none and doesn't write the file. Running
  `install` again (e.g. `--from`) writes a new first state, the previous one kept as `state.json.bak`.
- **Writes** (`State.write`) are atomic: a temporary file in the same directory (mode `0600`), `fsync`, a hard link
  of the previous state as `state.json.bak`, `rename` over `state.json`, `fsync` of the directory (mode `0700`).
  `install` writes under the target's root, still mounted, once the playbook has succeeded; `apply` writes in place.
- **Reads** (`State.read`) always look at the running system's `/`. A `state_version` newer than keystone's is
  refused before validating; an older one is migrated on the raw data (`_MIGRATIONS`), then validated. Reading never
  rewrites the file. A sample of every released version stays in `tests/fixtures/data/`.

`apply` flow: fetch into the mirror and resolve the ref to a commit → work on a temporary copy of that commit → check
`keystone.yml` requirements → validate → compare the install snapshot and the disk's identity → compute diff against the
last generation's `managed` set → show plan → confirm → run the system scope → append a generation, unless nothing
changed → leave the mirror at the commit → run the user scope.

`apply` follows the `ref` of `machine.yml` (a branch, a tag or a commit), or `--ref` for that run only, and each
generation will record the ref next to the commit, so the plan can say that a tag moved (ADR-0008).

Any destructive step (partitioning, removals) goes through an explicit plan-and-confirm gate.

---

## Secrets and ansible-runner

ansible-runner leaks what it is given (verified in its source, `config/runner.py`, `runner.py`, `utils/__init__.py`):

- `extravars` become a `-e '{...}'` **command-line argument**, visible in `ps` to any local user.
- `artifacts/<id>/command` records that command line **and the child's full environment** (`os.environ` plus
  `envvars`). Exporting `KEYSTONE_LUKS_PASSPHRASE` is enough for it to land there.
- Unless `suppress_env_files=True`, `extravars` and `envvars` are also written to `<private_data_dir>/env/`.

So secrets (password hashes, derived Wi-Fi PSK, LUKS passphrase) never travel in extravars or envvars:

1. `plan.py` keeps them in `Plan.secrets`, apart from `Plan.ansible_vars`.
2. `runner.py` writes them to a temporary `0600` JSON file, deleted when the run ends, and passes only its path
   (`keystone_secrets_path`).
3. The inventory exposes the file as `keystone_secrets` (`lookup('file', ...) | from_json`). Every task that
   consumes it sets `no_log: true`. The inventory itself holds no secret: ansible-runner writes it to the private
   data dir.
4. The environment variables the secrets came from (`Plan.secret_env_vars`) are blanked in the child's
   environment, so `artifacts/*/command` doesn't record them.

**(target)** Secrets won't come from the environment: each command decrypts the ones it uses from the config repo, before
changing anything. `apply` never needs the LUKS passphrase (ADR-0005). The file and the private data dir will be in
`/run/keystone`, the file encrypted with `ansible-vault` under a password made for each run (ADR-0018).

## Config values are data, not templates

Ansible templates the strings of the variables a task reads: Jinja written in a config value (an SSID with
`{{ … }}`) would run during the install, as root. Extra vars and the inventory count as trusted sources, in
ansible-core 2.18 and 2.19 alike (2.19's Data Tagging doesn't change it), so only a value marked unsafe stays data.
JSON, which ansible-runner uses for `extravars`, can't carry that mark
([#136](https://github.com/jcorgue/keystone/issues/136)):

- `runner.py` writes `Plan.ansible_vars` to a temporary YAML file with `_UnsafeDumper`, which tags every string
  `!unsafe` (numbers, booleans and null keep their type), and passes it as `-e @<file>`. The command line, and so
  `artifacts/*/command`, records the path, not the config.
- The inventory holds only keystone's own values. The roles read the config, the target disk included, from
  `keystone` alone.
- Secrets need nothing more: Ansible marks a lookup's result unsafe.

---

## ansible-runner gotchas

Each of these already caused a bug once:

- `inventory=` is a **dict**, which ansible-runner writes to `private_data_dir/inventory/hosts.json` (rewritten
  when it changes). A string is a path, and a relative one resolves against `private_data_dir/inventory/`: a wrong
  one silently loads an empty inventory, skips every host, and still reports `status: successful`.
- `private_data_dir` must be a **stable named path**, not `tempfile.mkdtemp()`. `rotate_artifacts` only prunes
  inside one `private_data_dir`; a fresh directory per run means orphaned directories pile up in the ISO's tmpfs.
- `ansible_runner.run()` is typed as `Transmitter | Worker | Processor | Runner` because of the `streamer=` kwarg,
  which keystone never passes. Narrow it with `isinstance(..., Runner)`, not `# type: ignore`.
- `private_data_dir` must **exist** before `run()`: ansible-runner raises `ValueError` otherwise, and only creates
  the subdirectories itself.
- Without `suppress_env_files=True`, the first run writes `env/extravars` and every later run passes that **stale
  file** (`-e @env/extravars`) before the fresh values.
- The config reaches Ansible namespaced under a single variable (`keystone`), from the extra vars file above, so it
  can't collide with Ansible's reserved variable names.
- `ansible_runner.run()` is used instead of `subprocess` + `ansible-playbook` for structured per-task events.
- ansible-runner passes the parent's environment to the child. Without `ANSIBLE_COLLECTIONS_PATH` in `envvars=`,
  Ansible searches `~/.ansible/collections` first: on the ISO that held whatever version `ansible-galaxy` had
  installed there, not the one CI tested.
- ansible-runner runs `ansible-playbook` from `PATH` unless `binary=` names one. The package's virtualenv is not on
  `PATH` (ADR-0010), so `runner.py` passes the one next to keystone's interpreter (`sys.prefix/bin`). With `binary=`,
  ansible-runner builds a raw command that **leaves out `playbook=`**: the playbook goes in `cmdline=`. In 2.4 that
  is all the raw mode drops for keystone (it also skips `module=` and process isolation, which keystone doesn't use).
  Putting the virtualenv on `PATH` in `envvars=` instead would reach every process Ansible starts, the target's
  through `arch-chroot` included, and let tasks find its `python` and console scripts before the system's.
- `skip_tags=` is added to the command line as it is: it must be one comma-separated string, not a list.
- Mocking `ansible_runner.run` hides both: the unit tests build the real `Runner` from the same arguments with
  `ansible_runner.interface.init_runner()`, without running it, and check that every argument `runner.py` passes
  reaches it (the command line, working directory, environment, options and event handler).

---

## Differences from NixOS

What keystone cannot provide, and the planned mitigation where one exists:

| NixOS property | keystone | Mitigation |
|----------------|----------|------------|
| Atomic upgrades | No — pacman mutates `/usr` in place | None |
| Boot-menu rollback to generations | No | Btrfs snapshots, undecided (ADR-0007) |
| Bit-for-bit reproducibility | No — Arch is rolling | `apply` never upgrades, so versions only change when the user runs `pacman -Syu` (ADR-0014, target). Pin the whole system to an Arch Linux Archive date (later); AUR can't be pinned |
| Removing undeclared things | Only what keystone itself installed (ADR-0004) | Opt-in strict mode (later) |
| Purity (nothing outside the config) | No — manual changes can't be prevented | Drift detection: `pacman -Qe`, `pacman -Qkk` (later) |
| Reliable dry run | Ansible `--check` is unreliable with `command:` | Compute the diff in Python before running |
| Declarative disks after install | Not in NixOS either | Immutable install snapshot (ADR-0003) |

---

## CLI

- Commands are wrapped in `@handle_exceptions`, which renders `KeystoneException` and Pydantic `ValidationError`
  as Rich panels and exits with the matching code. `load_host_config` validates the whole config of the host in one pass and
  raises `InvalidConfig` with each file's errors; the panel groups them under the file's repo-relative path. Exceptions never decide how the program ends, so a future UI
  can consume the same exceptions.
- Exceptions are built from data: each takes what went wrong (a path, a host, a command and its stderr), keeps it as
  attributes and builds its own message, so callers and tests read the data instead of parsing text. The causes of
  one error are subclasses of a family base (`InvalidRepo`, `CommandFailed`, `UnsupportedRepoURL`…), caught as the
  family. Every exception that is raised has an exit code of its own, so the code alone says what went wrong; codes
  are grouped in ranges by family, listed in the `exceptions.py` docstring. A family base is never raised and keeps
  the default code.
- Contract validators raise `PydanticCustomError(type, template, ctx)`: a stable snake_case `type`
  (`disk_not_found`), the data in `ctx` and the message as a template filled from it. The CLI shows the message; tests
  check location, type and context. A value that may be a secret (a password hash, a key) stays out of `ctx`.
- Warnings say that a valid config may not do what the user expects (it can't hibernate, some packages are ignored), or
  that a check was skipped. They subclass `KeystoneWarning`, carry their data like exceptions, and come from the
  contract and `plan.py` through `warnings.warn`, so every command shows them. `@handle_exceptions` shows them as
  warning panels, every time they are emitted, and passes other warnings to the handler that was in place; both are
  restored when the command ends. They never stop a command nor change its exit code.
- Unexpected exceptions are keystone bugs: print the full traceback (`console.print_exception()`, never with
  `show_locals`, since frame locals may hold secrets) and exit with 70 (`EX_SOFTWARE`).

## bootstrap.sh

Its only job on the live ISO is to make `keystone` runnable, from the same package the installed system gets
([ADR-0010](../adr/0010-self-contained-package.md)): build it from the source's `PKGBUILD`, extract it into
`/tmp/keystone` and symlink its `usr/bin/keystone` into `/usr/local/bin`. It then removes everything the build
needed: the build dependencies it installed (and their cached downloads) and the build directory.

It keeps the package itself as `/tmp/keystone.pkg.tar.zst`, which `keystone install` installs on the target: the
installed system gets exactly the keystone that installed it, a development tree included, and nothing is built twice.
On the ISO there is always a bootstrap.sh behind `keystone install` (the AUR package can't be installed there), so
`bash <(curl -fsSL …/bootstrap.sh)` is the one way to install keystone, for users and development alike
([#48](https://github.com/jcorgue/keystone/issues/48)). The file lives in the ISO's RAM and is gone after a reboot.

Before the confirmation prompt, `install` checks that the package is there and that its version (read from its
`.PKGINFO` with `bsdtar`, which reads zstd itself) is the running keystone's: `KeystonePackageMissing` (24) and
`KeystonePackageVersionMismatch` (25) both point back to bootstrap.sh. "Finalize the installation" then installs it,
whatever roles ran: it copies it ISO-side into the target's pacman cache (the chroot can't see the ISO's `/tmp`), where
it stays like any installed package, and the `pacman` module installs it from inside the chroot, so pacman owns it on
the target. The path is `KEYSTONE_PACKAGE` in `probe.py` and `PACKAGE_FILE` in bootstrap.sh, kept equal by a test.

- **The source is a checkout or a tarball, nothing else.** `KEYSTONE_SOURCE` is either the absolute path of a
  keystone checkout (one with a `PKGBUILD`; the sandbox sets `/media/keystone`) or the http(s) URL of a source tarball,
  `main` on GitHub by default ([#120](https://github.com/jcorgue/keystone/issues/120) points it at releases). Any other
  value fails first, before anything changes, instead of being guessed: bootstrap.sh works from `/tmp`, so a relative
  path would resolve there. The errors point at the sandbox's mount (`SANDBOX_SOURCE`, which a unit test keeps equal to
  `sandbox.sh`'s `GUEST_SOURCE`), and when that is the path given, at the mount itself.
- **Not `pacman -U`.** The ISO's root is an overlay of only 256 MB. The build dependencies fit (about 60 MB, removed
  afterwards), but the installed package (about 230 MB) doesn't. `/tmp` is a tmpfs the ISO sizes at half the RAM
  (2 GB with 4 GB); the build and the extracted package peak at about 550 MB there, so bootstrap.sh asks for 1 GB free
  and, short of it, prints the `mount -o remount,size=…` that makes room. It never resizes `/tmp` itself.
- **A temporary build user.** makepkg refuses to run as root, so it runs through `runuser` as a system user created for
  the build, with its home and `BUILDDIR`, `PKGDEST` and `SRCDEST` in `/tmp/keystone-build`. `SRCDEST` matters for a
  local checkout: makepkg downloads the sources next to the `PKGBUILD` by default, and the sandbox mounts the checkout
  read-only. The build user must also be able to read a local checkout: one it can't (under `/root`, say) fails right
  after the user is created, checked with `test -r` as that user rather than by reading modes, which would miss a parent
  directory it can't enter. The package's path comes from `makepkg --packagelist`; the `PKGBUILD` builds one package (no
  split packages, `!debug`), and anything else fails asking to report a keystone bug.
- **Only what it installed is removed.** The build dependencies are the `PKGBUILD`'s `makedepends`, read with
  `makepkg --printsrcinfo` so they are written in one place, plus `fakeroot`, which makepkg itself needs. `pacman -T`
  lists those missing before the build; only those are installed, and removed with `-Rns`. A failure or Ctrl+C rolls
  back the same way; a run killed before it could roll back leaves a build user and directory that the next run
  removes first.
- **A reinstall replaces the install only once the new one is complete.** The package and its extracted tree go to
  `.new` paths first, removed by the rollback like the rest of the build, so a failed or interrupted reinstall keeps
  the working install. The swap (remove the old tree, move the new one and the package into place, relink) ignores
  Ctrl+C, which would otherwise leave neither. Both installs are in `/tmp` meanwhile: the old one counts as used
  space, and a reinstall peaks at about 900 MB.
- **Nothing is rolled back during the prechecks.** They change nothing (`KEYSTONE_SOURCE`, root, the network,
  `/tmp`'s free space, then the reinstall prompt, so a run that can't build fails before asking), so Ctrl+C only
  triggers the rollback once they have passed.

`bash <(curl ...)` keeps stdin attached to the terminal; `curl | bash` does not. Interactive prompts only work
with the former.

## Integration tests

The integration tests install real systems in QEMU VMs. How they work, and the pitfalls already found:
[testing.md](testing.md#how-they-work).
