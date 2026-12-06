# ADR-0001: Two lifecycles: `install` and `apply`

Date: 2026-12-05

## Status

Accepted

## Context

keystone started as a one-shot installer. The goal is now a declarative system ("NixOS for Arch") that keeps the
machine in sync with its config repo over time. Disk layout is inherently non-idempotent: partitioning and
formatting destroy data. Everything else (packages, users, services, files) can converge.

## Decision

keystone has two distinct lifecycles, mirroring `nixos-install` / `nixos-rebuild switch`:

| Command | Runs on | Frequency | Idempotent |
|---------|---------|-----------|------------|
| `keystone install` | Arch live ISO | Once per machine | **No**: partitions and formats disks |
| `keystone apply` | The installed system | Any number of times | Yes: converges the system to the config |

`install` = disks + `pacstrap` + `apply` executed inside the chroot + persist initial state.

## Consequences

- The destructive surface is confined to one command that runs once.
- System roles must run unchanged in both contexts (chroot during install, local afterwards). See
  [architecture.md](../development/architecture.md#execution-contexts).
