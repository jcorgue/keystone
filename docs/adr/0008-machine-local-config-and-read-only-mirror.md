# ADR-0008: Machine-local config in `/etc/keystone`; the local clone is a read-only mirror

Date: 2026-12-06 (amended 2026-12-07 before implementation: local repos as a source, fixed mirror path, ADR-0009;
amended 2026-12-08 before implementation: `install` doesn't seed the mirror)

## Status

Accepted

## Context

After install, `sync` and `apply` need to know which repo, ref and host the machine follows. Passing them on every
command is error-prone. The information can't live in the config repo itself (chicken and egg), and the hostname
can't select the host because it is itself managed by `system.yml`.

The repo a machine follows is not always remote: after a first install with `keystone init` (ADR-0009) it is a
local working copy in the user's home, until the user publishes it.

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
```

| Path | Holds | Owner, mode | Written by |
|------|-------|-------------|------------|
| `/etc/keystone/machine.yml` | Which repo, ref and host this machine follows | root, world-readable | `install`; the user may edit it |
| `/var/lib/keystone/repo/` | Local clone of the config repo (the mirror) | root, world-readable | keystone only |
| `/var/lib/keystone/state.json` | What keystone applied (ADR-0003, ADR-0004) | root | keystone only |

**Configuration is always applied from the mirror.** The mirror is a read-only clone of `repo`, which may be an
`https://` URL or a local path (the working copy from ADR-0009): both go through the same code path. `sync` (run
by `apply`, or on its own) clones it if missing, otherwise runs `git fetch` + `git reset --hard origin/<ref>`.
`install` doesn't seed it: the first `sync` clones it, with the same result, since a seeded mirror would be reset
to `ref` anyway. A seed wouldn't protect against losing `repo` either: `machine.yml` points to `repo`, not to the
mirror. Config is edited elsewhere and committed; the machine always reflects one commit of
`repo`, uncommitted edits are never applied, and local edits to the mirror are discarded.

The mirror path is fixed: no option or `machine.yml` key changes it. Writing it needs root; reading it doesn't, so
commands that only read the config (e.g. a `plan` preview) run without `sudo`.

## Consequences

- Machine configuration lives in `/etc` and machine state in `/var/lib`, independent of any user's home: renaming
  or removing a user through `system.yml` can't break the mirror.
- `sync` stays trivial and every generation is traceable to a commit of `repo`.
- A machine can follow a local repo with no remote, and switch to a remote later by editing `repo`.
- `sync` needs root, because it writes the mirror. `apply` needs root anyway.
- Between `install` and the first `sync` there is no mirror: commands that only read it must say so and point to
  `sync` or `apply`.
- Protecting the mirror from the user adds no security: the user controls `repo` itself and can commit anything to
  it. The security boundary is who may run `apply` as root (sudo), not where the mirror lives.
- Rules out selecting the host from the hostname (renaming a host would make `apply` look for another one),
  applying the working copy directly (the `/etc/nixos` style: uncommitted edits would reach the system), a
  configurable mirror path, and storing repo/host in `state.json`.
- Later: private repos. Root has no credentials for them; `sync` can run the fetch as the user who invoked `sudo`
  (`SUDO_USER`), with their git credentials, or use a deploy key (tied to ADR-0005). Also a `keystone config`
  command if editing `machine.yml` by hand proves insufficient.
