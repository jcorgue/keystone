# ADR-0008: Machine-local config in `/etc/keystone`; the local clone is a read-only mirror

Date: 2026-12-06

Discussion: [#43](https://github.com/jcorgue/keystone/issues/43)

## Status

Accepted

## Context

After install, `apply` needs to know which repo, ref and host the machine follows. Passing them on every
command is error-prone. The information can't live in the config repo itself (chicken and egg), and the hostname
can't select the host because it is itself managed by the config.

The repo a machine follows is not always remote: after a first install with `keystone init` (ADR-0009) it is a
local working copy in the user's home, until the user publishes it.

The ref can be a branch, a tag or a commit: `install --ref` accepts the three. It can also change under keystone. A
branch moves with every commit, and a force-push rewrites it. A tag can be moved too, and git doesn't say so: a plain
`git fetch` keeps the old one silently. And users want to apply another version of their config now and then, e.g. to go
back to one that worked, without changing what the machine follows.

Alternatives discarded:

- **Only branches in `machine.yml`.** `--ref` needs tags and commits resolved anyway, so it saves nothing. After
  `install --ref v1.0.1` keystone would have to choose a branch to record, and the first `apply` would move the machine
  to a version nobody asked for.
- **`--ref` changes what the machine follows.** Trying a version once would silently stop the machine from receiving
  new commits.
- **Refusing a tag that moved.** Whoever can move a tag can usually push to the branch too, so it protects nothing.
- **A public `keystone sync`.** `apply` always fetches the repo first, so running it by hand would only serve to look
  at changes without applying them, which is the job of `keystone plan`
  ([#85](https://github.com/jcorgue/keystone/issues/85)).
- **Moving the mirror to the new commit at the start of the run, or once it is confirmed.** After a run that is
  cancelled, or that fails, the mirror would show a config the system doesn't have.

## Decision

`install` records which repo and host the machine follows in `/etc/keystone/machine.yml` on the target. Later
commands (`apply`) read it, so the repo and `--host` are never repeated on the CLI. It is named
`machine.yml`, not `keystone.yml`, so it can't be confused with the repo manifest (`<repo>/keystone.yml`,
ADR-0002).

```yaml
# /etc/keystone/machine.yml, written by `keystone install`, editable by hand
repo: https://github.com/<user>/<config-repo>.git   # or a local path, e.g. /home/<user>/keystone-config
ref: main                                           # a branch, a tag or a commit
host: laptop
```

| Path | Holds | Owner, mode | Written by |
|------|-------|-------------|------------|
| `/etc/keystone/machine.yml` | Which repo, ref and host this machine follows | root, world-readable | `install`; the user may edit it |
| `/var/lib/keystone/repo/` | Local clone of the config repo, at the last commit applied (the mirror) | root, world-readable | keystone only |
| `/var/lib/keystone/state.json` | What keystone applied (ADR-0011) | root, `0600` | keystone only |
| `/var/lib/keystone/secrets.key` | The key that opens the system's secrets (ADR-0005) | root, `0600` | `install`, or `apply` if it is missing or is another repo's |

**Configuration is always applied from a commit of the mirror.** The mirror is a read-only clone of `repo`, which may be
an `https://` URL or a local path (the working copy from ADR-0009): both go through the same code path. Config is edited
elsewhere and committed; the machine always reflects one commit of `repo`, uncommitted edits are never applied, and
local edits to the mirror are discarded.

**Every `apply` fetches first and moves the mirror last.** It clones the mirror if missing, otherwise fetches, and
resolves the ref to one commit. The plan and the run use a temporary copy of that commit. Once the system scope has
succeeded and its generation is recorded, the mirror is left at that commit. **So the mirror is always at the last
commit the system applied**, whatever happens to a run. These are internal steps, not a command.

`install` doesn't seed the mirror: the first `apply` clones it, with the same result. A seed wouldn't protect against
losing `repo` either: `machine.yml` points to `repo`, not to the mirror.

**Which ref `apply` follows:**

- **`ref` in `machine.yml` is what the machine follows.** A branch is the usual choice. With a tag or a commit the
  machine is pinned: `apply` says that it won't receive new commits.
- **`apply --ref <ref>` uses another ref for that run only.** It accepts the same three and never changes
  `machine.yml`: the next `apply` without `--ref` goes back to what the machine follows.
- **The remote wins.** A rewritten branch and a moved tag are followed, never refused. When a tag and a branch share a
  name, the tag wins, as in `install`.
- **No ref, no run.** If the ref doesn't exist in the repo, or the repo can't be reached, `apply` fails before changing
  the system. It never falls back to what the mirror had.
- **Each generation records the ref it applied**, next to the commit (ADR-0011). The plan compares both with the last
  generation and says when a tag has moved, or when the run goes back from a `--ref` to what the machine follows. A run
  that applies the same commit through another ref adds a generation, so the last one always names the last ref applied.

The mirror path is fixed: no option or `machine.yml` key changes it. Writing it needs root; reading it doesn't, so
commands that only read the config (e.g. a `plan` preview) run without `sudo`.

## Consequences

- Machine configuration lives in `/etc` and machine state in `/var/lib`, independent of any user's home: renaming
  or removing a user through the config can't break the mirror.
- Every generation is traceable to a commit of `repo`.
- Going back to an earlier config is `apply --ref <tag or commit>`. It brings back the config, not the package versions
  that were installed then.
- A ref is the whole config at that point, and passes the same checks as any other: `apply` refuses it if its install
  config isn't what was installed (ADR-0003), or if this keystone doesn't support its schema or version (ADR-0006).
- `apply` needs to reach the repo. A machine that follows a local repo doesn't need the network for this step.
- A machine can follow a local repo with no remote, and switch to a remote later by editing `repo`.
- Only root updates the mirror, and only `apply` moves it, so it can't show new commits to a command that runs without
  root: `keystone plan` has to get the repo some other way.
- Between `install` and the first `apply` there is no mirror: commands that only read it must say so and point to
  `apply`.
- Protecting the mirror from the user adds no security: the user controls `repo` itself and can commit anything to
  it. The security boundary is who may run `apply` as root (sudo), not where the mirror lives.
- Rules out selecting the host from the hostname (renaming a host would make `apply` look for another one),
  applying the working copy directly (the `/etc/nixos` style: uncommitted edits would reach the system), a
  configurable mirror path, and storing repo/host in `state.json`.
- Later: private repos over SSH ([#139](https://github.com/jcorgue/keystone/issues/139)). The access is the user's to
  configure. Root doesn't have it, so `apply` runs the fetch as the user who invoked `sudo` (`SUDO_USER`).
- Later: a `keystone config` command, so `machine.yml` needn't be edited by hand
  ([#159](https://github.com/jcorgue/keystone/issues/159)).
