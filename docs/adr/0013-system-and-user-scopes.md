# ADR-0013: Two scopes: `apply` runs as root, the user's part runs as the user

Date: 2026-12-27

Discussion: [#39](https://github.com/jcorgue/keystone/issues/39)

## Status

Accepted

## Context

`install` only runs on the live ISO, always as root. `apply` runs on a system in use, where not everything needs
root: packages, services and the boot do; the files in a user's home don't. Everything keystone applies today
belongs to the system. The user's configuration (ADR-0017) is the other half, and `apply` has to be designed knowing
where the line is.

What others do:

- **NixOS** needs root to activate a system (`sudo nixos-rebuild switch`, or `--elevate`). With home-manager as a
  NixOS module, that same command also applies each user's configuration, in a service that runs as that user.
- **home-manager standalone** is a separate command, without root and with its own generations.
- **nix-darwin** had options that applied to whoever ran the command. In 2025 it made the command require root and
  those options apply to a user declared in the configuration.

Unlike Nix, pacman can't install a package without root, so packages belong to the system even when only a user's
configuration needs them.

Other ways were discarded:

- **One command that applies more or less depending on `sudo`**: the same command would give different results.
- **A command per scope, with none that applies both**: a change to both scopes (a program and its configuration)
  would need two commands, in the right order.
- **`keystone apply --user` for the user scope alone.** It would look like a variant of `apply`, when one requires root
  and the other doesn't.

## Decision

**What keystone applies is split in two scopes, by who owns it, not by role or by who runs the command:**

| Scope | Holds | Runs as |
|-------|-------|---------|
| System | Packages, services, network, boot, and the accounts with their passwords and SSH keys | root |
| User | The user's own configuration, in their home: the `home` section (ADR-0017) | that user, never root |

**Two commands. Which one is run decides what is applied; running it with or without `sudo` never does:**

- **`keystone apply` applies everything** and requires root. Without it, it refuses to run and says so. It shows one
  plan with both scopes, asks for one confirmation, and applies the system scope first, then the user's.
- **`keystone apply-user` applies the user scope alone** and needs no root. Under `sudo` it drops to the user before
  reading or writing anything. It is a shortcut for changes that don't touch the system: nobody has to use it, since
  `apply` covers them too.

`install` applies both scopes too, so the first boot already has the user's configuration.

- **The user is the one the config declares** (`system.user.name`), not the one who runs the command nor `SUDO_USER`.
  `apply-user` refuses to run for an account that is neither that user nor root.
- **The user scope has one implementation**, which `install`, `apply` and `apply-user` share. Under root it runs as
  the user, so root never writes through paths the user controls nor leaves files of its own in their home.
- **Each scope has its own state and its own commit.** The system's state is the one in ADR-0011, written by root; the
  user's is written by the user, in their home. This refines ADR-0002: each scope reflects one commit of the
  repo, not necessarily the same one.
- **A failed system scope stops the run.** If only the user scope fails, the system scope stays applied and its
  generation recorded; `apply-user`, or another `apply`, retries the rest.

**What keystone keeps in the user's home:**

| Path | Holds |
|------|-------|
| `~/.local/state/keystone/state.json` | What the user scope applied, and its commit |
| `~/.local/state/keystone/backups/` | Files changed outside the repo, before overwriting them (ADR-0017) |
| `~/.local/share/keystone/home.key` | The key that opens the secrets of the home (ADR-0005) |
| `~/.cache/keystone/repo/` | `apply-user`'s own clone of the config repo |

- The paths are fixed. Variables like `XDG_STATE_HOME` may not be set under `sudo` or during `install`, and the user
  would end up with two states.
- **`apply-user` needs a clone of its own** because only root writes the mirror (ADR-0008). It follows the same `repo`
  and `ref` of `machine.yml`, and also applies only commits. `apply` doesn't use it.
- **`apply-user` warns when its commit also changes the system**: when the system part of the config differs from the
  mirror's, which is at the last commit the system applied. It says to run `apply`, and goes on.

## Consequences

- One command is enough to converge the machine, whatever changed.
- `apply` can be built with the system scope alone and gain the user's when it exists, without changing what the
  command means.
- After `apply-user`, the home can be at a newer commit than the system, until the next `apply`. A user's
  configuration can then refer to a program the system doesn't have yet, which is what the warning is for.
- Until the first `apply` there is no mirror, so `apply-user` can't tell whether its commit changes the system, and says
  so.
- `apply-user` reaches the repo with the user's own git credentials.
- The user scope has to work without an open session: during `install` nobody has logged in.
- `apply-user` isn't a partial `apply` by roles: it has its own plan, which shows exactly what it runs.
- Later: `apply` without root could ask for `sudo` itself instead of refusing, without changing what it applies.
