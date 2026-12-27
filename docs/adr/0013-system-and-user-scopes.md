# ADR-0013: Two scopes: `apply` runs as root, the user's part runs as the user

Date: 2026-12-27

Discussion: [#39](https://github.com/jcorgue/keystone/issues/39)

## Status

Accepted

## Context

`install` only runs on the live ISO, always as root. `apply` runs on a system in use, where not everything needs
root: packages, services and the boot do; the files in a user's home don't. Everything keystone applies today
belongs to the system. Per-user configuration ([#154](https://github.com/jcorgue/keystone/issues/154)) will add the
other half, and `apply` has to be designed knowing where the line is.

What others do:

- **NixOS** needs root to activate a system (`sudo nixos-rebuild switch`, or `--elevate`). With home-manager as a
  NixOS module, that same command also applies each user's configuration, in a service that runs as that user.
- **home-manager standalone** is a separate command, without root and with its own generations.
- **nix-darwin** had options that applied to whoever ran the command. In 2025 it made the command require root and
  those options apply to a user declared in the configuration.

Unlike Nix, pacman can't install a package without root, so packages belong to the system even when only a user's
configuration needs them.

Two other ways were discarded:

- **One command that applies more or less depending on `sudo`**: the same command would give different results.
- **A command per scope, with none that applies both**: a change to both scopes (a program and its configuration)
  would need two commands, in the right order.

## Decision

**What keystone applies is split in two scopes, by who owns it, not by role or by who runs the command:**

| Scope | Holds | Runs as |
|-------|-------|---------|
| System | Packages, services, network, boot, and the accounts with their passwords and SSH keys | root |
| User | The user's own configuration, in their home | that user, never root |

**Two commands. Which one is run decides what is applied; running it with or without `sudo` never does:**

- **`keystone apply` applies everything** and requires root. Without it, it refuses to run and says so. It shows one
  plan with both scopes, asks for one confirmation, and applies the system scope first, then the user's.
- **A second command applies the user scope alone** and needs no root. Under `sudo` it drops to the user before
  reading or writing anything. It is a shortcut for changes that don't touch the system: nobody has to use it, since
  `apply` covers them too. Its name and details are settled in
  [#154](https://github.com/jcorgue/keystone/issues/154).

`install` applies both scopes too, so the first boot already has the user's configuration.

- **The user is the one the config declares** (`system.user.name`), not the one who runs the command nor `SUDO_USER`.
  The user command refuses to run for an account that is neither that user nor root.
- **The user scope has one implementation**, which `install`, `apply` and the user command share. Under root it runs as
  the user, so root never writes through paths the user controls nor leaves files of its own in their home.
- **Each scope has its own state and its own commit.** The system's state is the one in ADR-0011, written by root; the
  user's is written by the user, in their home. This refines ADR-0002: each scope reflects one commit of the
  repo, not necessarily the same one.
- **A failed system scope stops the run.** If only the user scope fails, the system scope stays applied and its
  generation recorded; the user command, or another `apply`, retries the rest.

## Consequences

- One command is enough to converge the machine, whatever changed.
- `apply` can be built with the system scope alone and gain the user's when it exists, without changing what the
  command means.
- After the user command, the home can be at a newer commit than the system, until the next `apply`. A user's
  configuration can then refer to a program the system doesn't have yet: the command should warn about it.
- The user command can't update the mirror in `/var/lib/keystone/repo` (ADR-0008), which only root writes: to see new
  commits it needs a copy of the repo the user can write. `apply` needs none, since the user can read the mirror.
- The user scope has to work without an open session: during `install` nobody has logged in.
- The user command isn't a partial `apply` by roles: it has its own plan, which shows exactly what it runs.
- Later: `apply` without root could ask for `sudo` itself instead of refusing, without changing what it applies.
