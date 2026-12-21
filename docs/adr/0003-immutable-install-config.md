# ADR-0003: Install-time config is immutable after install

Date: 2026-12-05 (clarified 2026-12-20: the state file, ADR-0011, and the disk identity, ADR-0012)

## Status

Accepted

## Context

`install.yml` describes disk, layout, partitions, encryption, filesystem and boot. Repartitioning a live system
is not something keystone can do safely. NixOS has the same limit: disko is install-time only. Yet a user can
edit `install.yml` in the repo at any time, and `apply` must not silently ignore or act on that.

## Decision

`install.yml` cannot change after installation. At install time keystone stores a **normalized snapshot** of the
validated `InstallSpec` in the state file (ADR-0011). `apply` re-validates `install.yml`, compares it to the
snapshot, and refuses to run if it differs, showing a field-level diff.

- The comparison uses the canonical `model_dump(mode="json")`, never raw file bytes: comments, key order or
  `512 MiB` vs `512 mib` must not count as changes.
- A full snapshot is stored, not just a hash, so the error can say *what* changed.
- Disks are recorded and compared by stable identity (the partition table identifier, ADR-0012),
  not by the path the config gives, since `/dev/sdX` / `/dev/nvmeXnY` ordering is not stable across boots.

## Consequences

- Install-time edits are caught with a precise error instead of being ignored or applied destructively.
- Later: an explicit allowlist of safe install-time changes (e.g. growing an LV into free VG space).
