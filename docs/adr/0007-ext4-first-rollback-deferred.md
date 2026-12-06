# ADR-0007: ext4 for the first release; rollback deferred

Date: 2026-12-05

## Status

Accepted

## Context

pacman upgrades are not atomic. Snapshot-based rollback (Btrfs + snapper + snap-pac + grub-btrfs) is the most
valuable mitigation, but it is a separate feature with its own partition layout and boot implications.

## Decision

The first release supports ext4 (standard and LVM layouts) only. Snapshot-based rollback is undecided and out of
scope for now.

## Consequences

- The `install`/`apply` model can be validated without the extra layout and boot complexity.
- No rollback to a previous generation in the first release.
