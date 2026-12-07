# ADR-0008: Machine-local config in `/etc/keystone`; the local clone is a read-only mirror

Date: 2026-12-06

## Status

Accepted

## Context

After install, `sync` and `apply` need to know which repo, ref and host the machine follows. Passing them on every
command is error-prone. The information can't live in the config repo itself (chicken and egg), and the hostname
can't select the host because it is itself managed by `system.yml`.

## Decision

`install` records which repo and host the machine follows in `/etc/keystone/machine.yml` on the target. Later
commands (`sync`, `apply`) read it, so the repo URL and `--host` are never repeated on the CLI. It is named
`machine.yml`, not `keystone.yml`, so it can't be confused with the repo manifest (`<repo>/keystone.yml`,
ADR-0002).

```yaml
# /etc/keystone/machine.yml, written by `keystone install`, editable by hand
repo: https://github.com/<user>/<config-repo>.git
ref: main
host: laptop
```

| Path | Holds | Written by |
|------|-------|------------|
| `/etc/keystone/machine.yml` | Which repo, ref and host this machine follows | `install`; the user may edit it |
| `/var/lib/keystone/repo/` | Local clone of the config repo | `sync` only |
| `/var/lib/keystone/state.json` | What keystone applied (ADR-0003, ADR-0004) | keystone only |

The local clone is a **read-only mirror**: `sync` runs `git fetch` + `git reset --hard origin/<ref>`. Config is
edited elsewhere and pushed; the machine always reflects one commit of the remote. Local edits to the clone are
discarded.

## Consequences

- Machine configuration lives in `/etc`, separate from state that only keystone writes.
- `sync` stays trivial and every generation is traceable to a pushed commit.
- Rules out selecting the host from the hostname (renaming a host would make `apply` look for another one),
  editing the config in place on the machine (the `/etc/nixos` style), and storing repo/host in `state.json`.
- Later: credentials for private repos (root needs a deploy key or token; tied to ADR-0005), and a
  `keystone config` command if editing the file by hand proves insufficient.
