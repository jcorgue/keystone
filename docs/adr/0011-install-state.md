# ADR-0011: The state file records what keystone did

Date: 2026-12-20

Discussion: [#113](https://github.com/jcorgue/keystone/issues/113)

## Status

Accepted

## Context

`apply` needs to know what `install` and earlier runs did, and none of it can be read back from the machine or the
config repo:

- the install snapshot that `apply` compares the config against, since install-time config is immutable (ADR-0003);
- what keystone installed, generation by generation, since it only removes what it installed itself (ADR-0004);
- which disk keystone installed, by its partition table identifier (ADR-0012).

ADR-0008 already places this file at `/var/lib/keystone/state.json`, next to the mirror, but no decision says what
it holds, when it is written or how it changes between keystone versions. Without it, a machine installed now can
never be applied later.

## Decision

**`/var/lib/keystone/state.json` is the source of truth for what keystone did on the machine.** Only keystone
writes it, as root, with mode `0600`. What the machine follows (repo, ref, host) stays in `machine.yml`
(ADR-0008); the state records what was applied.

```jsonc
{
  "state_version": 1,
  "install": {
    "snapshot": { "storage": { /* InstallSpec.snapshot(), ADR-0003 */ } },
    "disk": { /* partition table identifier of the installed disk, and a readable path, ADR-0012 */ },
    "user": "alice"
  },
  "generations": [
    {
      "number": 1,
      "ref": "main",
      "commit": "<sha of the config repo>",
      "keystone_version": "0.1.0",
      "applied_at": "2026-12-20T10:00:00Z",
      "managed": {
        "packages": ["gdm", "git", "gnome", "mesa", "neovim", "openssh", "paru-bin", "zsh"],
        "services": ["sshd", "gdm"],
        "authorized_keys": [{ "user": "alice", "key": "ssh-ed25519 AAAA…" }],
        "files": ["/etc/NetworkManager/system-connections/home.nmconnection"]
      }
    }
  ]
}
```

- **`install` writes the first state, `apply` appends a generation.** `apply` never creates the state.
- **The state's size stays bounded.** `apply` runs again and again, so the state keeps only the last 20
  generations; `number` keeps counting, so it still tells how many runs completed. A run whose ref, commit and
  `managed` equal the last generation's adds none and doesn't write the state: it changed nothing the state describes.
  Only the last generation is read (ADR-0004 removes what it lists and the new config doesn't); the earlier ones are a
  short history for the user. When each run happened, whatever it changed, goes to the logs
  ([#129](https://github.com/jcorgue/keystone/issues/129)).
- **The state is written only after a successful run.** keystone writes it from Python once the playbook has
  succeeded, never from Ansible: during `install`, under the target's root, which the playbook leaves mounted;
  during `apply`, in place. A failed run leaves the state as it was, so the last generation always describes a run
  that completed.
- **Writes are atomic:** a temporary file in the same directory, `fsync`, `rename` over `state.json`, then
  `fsync` of the directory. The previous state is kept as `state.json.bak`.
- **What `install` decided is grouped under `install`** and never changes afterwards: the snapshot of the config,
  the disk identity and the user. The snapshot and the disk are kept apart because they are checked apart: the
  snapshot is the config and is compared as data, the disk is read from the machine and compared by identity, with
  its own error. Its readable path is only for messages and is never compared: it can change while the disk stays
  the same.
- **The install snapshot is stored as data**: `InstallSpec.snapshot()`, the normalized `model_dump(mode="json")`
  without what doesn't shape the installed system, so changing it is not refused: `storage.disk`, which is compared by
  identity instead (ADR-0012), the passphrase's reference, which only `install` reads, and `lvm_config` outside the
  LVM layout. `apply` compares it with the current config's `snapshot()` as plain data, so the difference names each
  field. It is never validated back into an
  `InstallSpec`: that runs the live-system checks, and the free-space check fails on the installed disk.
- **`managed` holds what keystone applied because the config declares it**, so that `apply` removes it once the
  config no longer does (ADR-0004). The test is "if it disappeared from the config, should `apply` remove it?":
  - In: what the user declares, and what keystone derives from a declaration, since dropping the declaration should
    drop it too: `packages.extra`, the packages and service of `security.ssh`, of `desktop` and of the video drivers
    (the ones `auto` picks included), `paru` and its build dependencies, the shell's package, the SSH keys keystone
    authorized, and the files named after a config value, like the Wi-Fi profile, whose old name only the state
    knows.
  - Out: what keystone always applies, whatever the config says (the base packages, GRUB, NetworkManager, the LUKS
    keyfiles), and the settings files that always exist (`hostname`, `locale.conf`, `sshd_config` lines...): a
    change rewrites them, it never removes them, and the roles converge them without the state.
  - Packages are recorded by the names keystone asks pacman for, a group like `gnome` included; their dependencies
    go with them. **The base packages are subtracted**, so `apply` never removes one, even if the config declared
    it (`shell: bash`, or a base package listed in `extra`).
  - **Declaring something hands it to keystone**, even if it was installed by hand before: it is recorded, and
    removed once the config drops it. Recording only what a run actually installed would follow ADR-0004 more
    literally, but would make what `apply` removes depend on the machine's history instead of on the config.
- **One user account, whose name can't change** in the first release. The state records the name `install`
  created, and `apply` refuses a different `system.user.name`, like a change to the install config: renaming or
  removing an account can lose its home, and every user setting assumes one user. More accounts:
  [#127](https://github.com/jcorgue/keystone/issues/127).
- **A missing state is an error in `apply`.** Either keystone didn't install this machine, or its state is lost;
  in the first release the only way out is to reinstall. keystone manages machines it installed from scratch.
- **`state_version` versions the whole file**, the install snapshot included. Like the config's `schema_version`,
  it is an integer that changes only on a breaking change to the format. The snapshot is stored in the config's
  format, so a breaking schema change that touches `InstallSpec` raises `state_version` too, and its migration
  converts the snapshot. So does any other change to the shape of `snapshot()`, a new field with a default
  included: its migration adds what earlier installs actually had, rather than letting the default stand in for
  it (a new `filesystem` defaulting to `btrfs` must not pass for a machine installed with ext4).
- **keystone migrates older states itself.** It reads the state, applies the migrations from its version to the
  current one in order, then validates the result against the current model. The migrated state is only written
  with the next generation: a command that only reads the state never changes it. A state newer than keystone
  supports is refused, since keystone can't know what its fields mean and would drop them on the next write.
  Every version since the first release stays readable, each with a sample state in the tests.

## Consequences

- `apply` can enforce ADR-0003 and ADR-0004 from one file it owns, and a newer keystone reads every state an older
  one wrote, without the user doing anything.
- Something a failed run installed is not in `managed` until a later run completes and declares it: if it is
  removed from the config before then, keystone doesn't remove it. Recording a run that didn't finish would be
  worse: its `managed` set could list things never installed, or miss things that were.
- A package the user had installed by hand, then declared and later dropped from the config, is removed: once
  declared, it is keystone's.
- The state holds no full history: generations older than the last 20 are dropped, and a run that changed nothing
  leaves no generation, so its `keystone_version` and time are only in the logs.
- Renaming the user means reinstalling until [#127](https://github.com/jcorgue/keystone/issues/127) lands.
- Downgrading keystone after a `state_version` bump stops `apply` until keystone is upgraded again; `state.json.bak`
  only holds the state before the last write.
- Adopting a machine installed by hand (system part only, with no install snapshot) and recovering a lost state
  are left for after the first release.
