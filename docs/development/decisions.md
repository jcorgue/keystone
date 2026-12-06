# Design decisions

Short, numbered records of decisions that shape the project. Each entry states the decision, why, and what it
rules out. Superseded entries are kept and marked, not deleted.

---

## 001 — Two lifecycles: `install` and `apply`

**Decision.** keystone has two distinct lifecycles, mirroring `nixos-install` / `nixos-rebuild switch`:

| Command | Runs on | Frequency | Idempotent |
|---------|---------|-----------|------------|
| `keystone install` | Arch live ISO | Once per machine | **No** — partitions and formats disks |
| `keystone apply` | The installed system | Any number of times | Yes — converges the system to the config |

`install` = disks + `pacstrap` + `apply` executed inside the chroot + persist initial state.

**Why.** Disk layout is inherently non-idempotent; everything else can converge. Separating them keeps the
destructive surface confined to one command that runs once.

**Consequence.** System roles must run unchanged in both contexts (chroot during install, local afterwards).
See [architecture.md](architecture.md#execution-contexts).

---

## 002 — The config lives in a user-owned git repository, multi-host

**Decision.** A config repository is mandatory. No USB bundle, no ad-hoc local file as the primary flow.
The repository layout supports several hosts from day one, even if a user only has one:

```
<repo>/
├── keystone.yml              # repo-wide: schema_version, required keystone version
└── hosts/
    └── <hostname>/
        ├── install.yml       # install-time, immutable after install (see 003)
        └── system.yml        # convergent, applied on every `keystone apply`
```

`install` always requires `--host` (on the ISO the hostname is `archiso`, so it can't select anything).

**Why.** A repo is the single source of truth, versioned and reviewable. Multi-host is cheap to support now and
expensive to retrofit, since it changes the layout of every user's repo.

**Rules out.** `keystone prepare` and the labelled-USB bundle flow — both are removed.

Where the repo lives on the installed system and how `apply` selects a host: see 008.

**Open** (deferred until the install phase works end to end):

- Privilege boundaries: what runs as root versus as a user, and how system-level configuration is separated from
  per-user configuration (users, not only hosts — the NixOS / home-manager split).
- Shared config across hosts (e.g. `common/`) and its merge semantics.

---

## 003 — Install-time config is immutable after install

**Decision.** `install.yml` (disk, layout, partitions, encryption, filesystem, boot) cannot change after
installation. At install time keystone stores a **normalized snapshot** of the validated `InstallSpec` in the
state file. `apply` re-validates `install.yml`, compares it to the snapshot, and refuses to run if it differs,
showing a field-level diff.

- The comparison uses the canonical `model_dump(mode="json")`, never raw file bytes — comments, key order or
  `512 MiB` vs `512 mib` must not count as changes.
- A full snapshot is stored, not just a hash, so the error can say *what* changed.
- Disks are recorded by stable identity (`/dev/disk/by-id/...`), since `/dev/sdX` / `/dev/nvmeXnY` ordering
  is not stable across boots.

**Why.** Repartitioning a live system is not something keystone can do safely. NixOS has the same limit:
disko is install-time only.

**Later.** An explicit allowlist of safe install-time changes (e.g. growing an LV into free VG space).

---

## 004 — Removal semantics: managed resources only

**Decision.** When something disappears from `system.yml`, keystone removes it **only if keystone installed it**
in a previous generation. The state file records managed packages, services and files per generation; removal is
`previous_managed - current_declared`.

**Why.** Safe on first adoption and coexists with manual `pacman -S`. A strict mode ("only what is declared may
be installed", à la decman/aconfmgr) is riskier and deferred.

**Later.** A drift warning for explicitly installed packages not in the config, and an opt-in strict mode.

---

## 005 — Secrets come from environment variables

**Decision.** The LUKS passphrase and Wi-Fi passphrase are read from environment variables at runtime, never
stored in the repo. User passwords are stored as SHA-512 crypt hashes (`$6$...`).

**Why.** `cryptsetup` and NetworkManager/iwd do not accept a pre-hashed secret the way `/etc/shadow` does.

**Known gap.** In a public repo, password hashes are exposed to offline cracking. SOPS or ansible-vault will be
added later.

**Constraint.** Secrets must never reach the `ansible-playbook` command line (see
[architecture.md](architecture.md#secrets-and-ansible-runner)).

---

## 006 — Distribution: AUR package; the repo pins the keystone version

**Decision.** keystone is distributed as an AUR package and installed on the target during `install`.
`keystone.yml` declares the keystone version the repo targets, plus a `schema_version`. keystone refuses to apply a
repo whose requirements it does not satisfy.

**Why.** Roles ship inside the Python package, so config and keystone version must be pinned together —
the role a `flake.lock` plays in NixOS.

**Until the AUR package exists.** On the ISO, `bootstrap.sh` installs keystone into a venv as it does today.

---

## 007 — ext4 for the first release; rollback deferred

**Decision.** The first release supports ext4 (standard and LVM layouts) only. Snapshot-based rollback
(Btrfs + snapper + snap-pac + grub-btrfs) is undecided and out of scope for now.

**Why.** Rollback is the most valuable mitigation for pacman's non-atomic upgrades, but it is a separate feature
with its own layout and boot implications. It is not needed to validate the `install`/`apply` model.

---

## 008 — Machine-local config in `/etc/keystone`; the local clone is a read-only mirror

**Decision.** `install` records which repo and host the machine follows in `/etc/keystone/keystone.yml` on the
target. Later commands (`sync`, `apply`) read it, so the repo URL and `--host` are never repeated on the CLI.

```yaml
# /etc/keystone/keystone.yml — written by `keystone install`, editable by hand
repo: https://github.com/<user>/<config-repo>.git
ref: main
host: laptop
```

| Path | Holds | Written by |
|------|-------|------------|
| `/etc/keystone/keystone.yml` | Which repo, ref and host this machine follows | `install`; the user may edit it |
| `/var/lib/keystone/repo/` | Local clone of the config repo | `sync` only |
| `/var/lib/keystone/state.json` | What keystone applied (003, 004) | keystone only |

The local clone is a **read-only mirror**: `sync` runs `git fetch` + `git reset --hard origin/<ref>`. Config is
edited elsewhere and pushed; the machine always reflects one commit of the remote. Local edits to the clone are
discarded.

**Why.** The config can't live in the repo it points to (chicken and egg). It is machine configuration, so it
belongs in `/etc`, separate from state that only keystone writes. A mirror keeps `sync` trivial and makes every
generation traceable to a pushed commit.

**Rules out.** Selecting the host from the hostname (the hostname is itself managed by `system.yml`, so renaming
a host would make `apply` look for another one), editing the config in place on the machine (the `/etc/nixos`
style), and storing repo/host in `state.json`.

**Later.** Credentials for private repos (root needs a deploy key or token; tied to 005), and a
`keystone config` command if editing the file by hand proves insufficient.
