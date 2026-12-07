# ADR-0008: Machine-local config in `/etc/keystone`; the local clone is a read-only mirror

Date: 2026-12-06 (amended 2026-12-07 before implementation: mirror in the user's home, local repos, ADR-0009)

## Status

Accepted

## Context

After install, `sync` and `apply` need to know which repo, ref and host the machine follows. Passing them on every
command is error-prone. The information can't live in the config repo itself (chicken and egg), and the hostname
can't select the host because it is itself managed by `system.yml`.

The repo a machine follows is not always remote: after a first install with `keystone init` (ADR-0009) it is a
local working copy in the user's home, until the user publishes it. Fetching the repo shouldn't need root.

## Decision

`install` records which repo and host the machine follows in `/etc/keystone/machine.yml` on the target. Later
commands (`sync`, `apply`) read it, so the repo and `--host` are never repeated on the CLI. It is named
`machine.yml`, not `keystone.yml`, so it can't be confused with the repo manifest (`<repo>/keystone.yml`,
ADR-0002).

```yaml
# /etc/keystone/machine.yml, written by `keystone install`, editable by hand
repo: https://github.com/<user>/<config-repo>.git   # or a local path, e.g. /home/<user>/keystone-config
ref: main
host: laptop
mirror: /home/<user>/.local/share/keystone/repo
```

| Path | Holds | Owner | Written by |
|------|-------|-------|------------|
| `/etc/keystone/machine.yml` | Which repo, ref and host this machine follows, and where the mirror is | root | `install`; the user may edit it |
| `~/.local/share/keystone/repo/` | Local clone of the config repo (the mirror) | user | `sync` only |
| `/var/lib/keystone/state.json` | What keystone applied (ADR-0003, ADR-0004) | root | keystone only |

The mirror is a **read-only clone** of `repo`, which may be an `https://` URL or a local path (the working copy
from ADR-0009). `sync` runs as the user, without root: it clones if the mirror is missing, otherwise runs
`git fetch` + `git reset --hard origin/<ref>`. Config is edited elsewhere (the working copy) and committed; the
machine always reflects one commit of `repo`, and uncommitted edits are never applied. Local edits to the mirror
are discarded.

The mirror lives in the user's data directory (XDG, `~/.local/share/keystone/repo`) by default.
`keystone install --local-mirror <path>` chooses another path; it is recorded in `machine.yml`.

## Consequences

- Machine configuration lives in `/etc`, separate from state that only keystone writes.
- `sync` stays trivial, needs no root, and every generation is traceable to a commit of `repo`.
- A machine can follow a local repo with no remote, and switch to a remote later by editing `repo`.
- `apply` still needs root for system changes (packages, services). It reads a mirror the user can write to, so
  whoever controls the user account controls what root applies. Acceptable while that user is the machine's
  admin (in `wheel`); which steps run as root and which don't is decided in #39.
- Rules out selecting the host from the hostname (renaming a host would make `apply` look for another one),
  applying the working copy directly (the `/etc/nixos` style: uncommitted edits would reach the system), and
  storing repo/host in `state.json`.
- Later: credentials for private repos (a token or deploy key, now in the user's own git setup; tied to
  ADR-0005), and a `keystone config` command if editing the file by hand proves insufficient.
