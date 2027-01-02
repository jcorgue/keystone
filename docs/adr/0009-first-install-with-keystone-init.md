# ADR-0009: First install without a repo: `keystone init`

Date: 2026-12-07

## Status

Accepted

## Context

ADR-0002 makes a config repo mandatory. A user who installs keystone for the first time has no repo yet, and
writing one by hand from the live ISO is tedious and error-prone: two YAML files from scratch, disk names to look
up, a SHA-512 password hash to generate. Requiring another machine to prepare the repo beforehand is a barrier for
exactly the users trying keystone for the first time.

NixOS solves this by generating the config on the machine being installed: `nixos-generate-config` writes a
hardware config from what it detects plus a template, the user adjusts a few lines and runs `nixos-install`. The
config is put under git afterwards. Installs from an existing repo (`nixos-install --flake ...`) come later, for
new machines and reinstalls.

## Decision

The first install generates the repo on the ISO; publishing it to a remote comes later.

```bash
keystone init --host laptop                          # ./keystone-config: a git repo with the config of laptop
keystone install --host laptop ./keystone-config     # a local path, or an https:// URL for an existing repo
```

- `keystone init [path]` generates the repo in `path`, `./keystone-config` by default. On the ISO this location is
  temporary (the live system runs from RAM); it only has to survive until `install`.
- It prefills everything `probe.py` can detect on the machine it runs on (disk, boot mode, GPU, Wi-Fi interface,
  the current keymap and timezone) and asks only what can't be detected: user name, password (hashed by keystone), hostname and whether
  to encrypt. The output validates with the same models as `keystone validate`, so it can be installed without
  editing.
- It stores the password hash as an encrypted secret. Being the first one, it creates the keys of the repo, and `init`
  shows the master password (ADR-0005).
- `keystone init` is not limited to the ISO. On any machine, e.g. a system keystone already
  manages, it generates a template to edit: the starting point for a new host, or for a repo prepared before
  booting the ISO. The detected values describe the machine it runs on, so for another target they are defaults to
  review. `init` only writes files: it never touches disks, and nothing is installed until `install`.
- A repo `init` didn't create only lacks the manifest, whose values keystone knows better than the user.
  `keystone init --manifest-only [path]` writes it in an existing directory, the current one by default. It asks
  nothing, never overwrites a manifest and doesn't commit: the repo is the user's.
- When `install` is given a local path, it clones the repo, with its full history and all its branches, to the
  target as the user's working copy: `/home/<user>/keystone-config` by default, or the absolute path given with
  `install --clone-to <path>`, owned by the user. `/etc/keystone/machine.yml` points to the working copy; the
  first `apply` clones the mirror in `/var/lib/keystone/repo` from it (ADR-0008). Configuration is always applied
  from the mirror, never from the working copy.
- The working copy keeps its `origin` remote, pointing to the repo's path on the ISO, which doesn't exist after
  reboot. Removing it would drop the branches never checked out (`origin/*`), and keystone never uses the working
  copy's remotes. To publish, the user runs `git remote set-url origin <url>` (not `git remote add`).
- A local repo must be a git working tree with `keystone.yml`, `keystone-key.yml` and `hosts/` committed; `install`
  refuses uncommitted changes. The installed system then matches exactly one commit, the one the working copy and
  the mirror start from. `keystone init` commits the skeleton it generates.
- Later, the user sets the remote's URL, pushes, and may point `machine.yml` to the URL. The working copy is the user's: it
  can be moved, as long as `machine.yml` follows it. Other machines and reinstalls install from the URL, as
  ADR-0002 describes; with a URL, `install` creates no working copy.

## Consequences

- No second machine is needed: the whole first install happens on the ISO.
- `keystone init` ([#55](https://github.com/jcorgue/keystone/issues/55)) is part of the first milestone, not a later convenience.
- The repo is still the single source of truth from the first install on; it just starts local.
- Password hashing can't rely on Python's `crypt` module, removed in 3.13: `openssl passwd -6` (present on the
  ISO) or a library.
- Rules out: editing the config by hand on the ISO as the primary flow, requiring a prepared repo for the first
  install, and installing over SSH from another machine as the primary flow. The latter fits Ansible well and
  can be added later as an option, like `nixos-anywhere`.
