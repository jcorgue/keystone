# ADR-0017: The user's configuration: files and dconf keys under `home`

Date: 2026-12-28

Discussion: [#154](https://github.com/jcorgue/keystone/issues/154)

## Status

Accepted

## Context

ADR-0013 splits what keystone applies in two scopes, but doesn't say what the user's holds. The reference was a real
dotfiles repo of 121 files. Almost all of them only have to be put in place. The rest was a dump of GNOME's settings,
which live in dconf, not in files.

Two things shape the decision:

- **Applications write to their own configuration.** VS Code saves in `settings.json` what is changed in its interface,
  and GNOME keeps in dconf both what the user chose and its own state (window sizes, last folders, history).
- **Most GNOME Shell extensions aren't in Arch's repositories.** Of the nine in use on that machine, two were. GNOME
  Shell itself updates the ones in the user's home from [extensions.gnome.org](https://extensions.gnome.org).

Alternatives discarded:

- **Links to the repo.** Editing a file would change the system without a commit or a plan.
- **Links to a read-only copy**, as home-manager does. Applications that save their own settings would fail.
- **A `home/` directory in the repo that mirrors the user's**, with nothing to declare. Shorter, but the config wouldn't
  say what keystone manages.
- **`files` as a list of sources and destinations.** Lists add up (ADR-0002), so `common` and a host could declare the
  same destination twice.
- **A key for each GNOME setting** (`theme`, `icons`...). keystone would have to follow GNOME's changes, and some
  setting would always be missing.
- **Extensions from the AUR.** Each one would be declared twice, as a package and as an extension.
- **A command to restore a backup.** The next `apply` would overwrite the file again: what keeps a change is the repo.

## Decision

**The `home` section holds everything the user scope applies, and nothing else does:**

```yaml
home:
  files:
    ~/.aliases: files/aliases
    ~/.config/fish: files/fish            # a whole directory
  dconf:
    org/gnome/desktop/interface:
      icon-theme: Papirus
  gnome:
    extensions:
      - dash-to-dock@micxgx.gmail.com
    custom_keybindings:
      - name: Terminal
        binding: <Super>Return
        command: alacritty
```

**`files` maps each destination to its source.**

- The destination is in the user's home. The source is relative to the file that declares it and has to resolve inside
  `hosts/`, like an import (ADR-0002).
- A source may be a directory. keystone manages the files it has in the repo, and leaves alone anything else in the
  destination.
- **The host wins over `common`, as in everything else** (ADR-0002). The same destination in both: only the host's
  source is used. A directory in one and a file inside it in the other: the host's version of that file is used, and
  the rest of the directory stays. Two entries of the same host, or of `common`, that reach the same file are an
  error.
- Files are copied, with their executable bit. A symbolic link is copied as a link.

**A change made outside the repo is never lost silently.** The user's state keeps a hash of each file as keystone left
it, so keystone can tell who changed it:

| The file in the home | What `apply` does |
|----------------------|-------------------|
| Is as keystone left it | Updates it |
| Was changed, or keystone never wrote it | Shows the difference in the plan, and keeps a backup before overwriting it |

Backups are plain files in `~/.local/state/keystone/backups/`. The run ends by saying where each one is, and old ones
are deleted. `install` overwrites without a backup: there is nothing of the user's yet.

**`dconf` holds the keys as GNOME names them, and keystone only manages the declared ones.** A setting only gets a
form of its own, under `gnome`, when writing its keys is awkward. What has such a form can't also be declared under
`dconf` (the extensions, in `org/gnome/shell: enabled-extensions`): it is an error, since the two could disagree.

- **`gnome.custom_keybindings`**: in dconf, each one needs a path of its own and an entry in a list.
- **`gnome.extensions`**: the UUIDs to enable. One that is already installed, by a package or by `files`, is only
  enabled. A missing one is downloaded from extensions.gnome.org to the user's home, in the version for the installed
  GNOME. If there is none, keystone warns and goes on. It never updates them, and leaves alone the ones enabled by hand.

**What is no longer declared is removed** (ADR-0004):

- A file is deleted, with a backup if it was changed. So is a directory left empty, if keystone created it.
- A dconf key goes back to its default, unless it was changed by hand: then keystone leaves it and warns.

## Consequences

- An existing dotfiles repo can be moved almost as it is. A theme needs nothing of its own: packages and dconf keys.
- Keeping a change that an application made means taking it to the repo by hand.
- A new file outside the declared directories needs its line in the config.
- The contents of `files` are in the repo and in the mirror, which every account of the machine can read: they can't
  hold secrets. How one can come from the encrypted `home.secrets` (ADR-0005) is discussed in
  [#194](https://github.com/jcorgue/keystone/issues/194).
- Extensions are third-party code that keystone can't verify: extensions.gnome.org publishes no signature.
- After upgrading GNOME, an extension may not work until GNOME updates it, or until its author supports the new version.
  An extension installed by a run is active after logging in again.
- More users ([#127](https://github.com/jcorgue/keystone/issues/127)) can each have a `home` block, with the same
  format.
- `files` can later take a block with `source` and `mode` instead of the source, without a new schema (ADR-0016).
