# ADR-0012: The installed disk is identified by its partition table identifier

Date: 2026-12-21

Discussion: [#113](https://github.com/jcorgue/keystone/issues/113)

## Status

Accepted

## Context

`apply` has to know that the disk in the config is the one keystone installed (ADR-0003). A device name like
`/dev/sda` can name another disk after a reboot, and a `/dev/disk/by-id` path isn't always there: a virtio disk
without a serial has none.

Every disk keystone partitions gets a partition table identifier (the GPT disk GUID, or the MBR disk signature of
an `msdos` label), random, chosen by the partitioning tool. It stays the same until the disk is partitioned again,
whatever name the kernel gives the disk.

The installed system finds its other devices by UUID too: the kernel command line (`cryptdevice=UUID=…`,
`resume=UUID=…`) and `/etc/crypttab`. The `boot` and `pacstrap` roles read those UUIDs from the devices with
`blkid` while the playbook runs.

Two other ways were discarded:

- **keystone generates every UUID and sets it** (`sfdisk --disk-id`, `cryptsetup luksUUID --uuid`, `mkswap -U`), so
  Python builds the kernel command line and crypttab. The plan then needs the UUIDs before the playbook runs, so a
  re-run in the same ISO session has to reuse the ones of the run that set the disk up: a file of identifiers to
  keep, read back and validate against the config, and roles that read each UUID before setting it to stay
  idempotent. All of that to test in Python what Jinja only concatenates; the decisions about which parameters to
  write are made in Python already, and the integration tests boot every layout.
- **UUIDs derived from the config** (`uuid5` of host and partition) would be known in advance, but two disks
  installed with the same host would get the same ones, and anything that boots from `UUID=` could then pick the
  wrong disk.

## Decision

**The disk's identity is its partition table identifier, read and recorded at install**, not its name. Once the
install succeeds, keystone reads the identifier of the disk it set up and stores it in the state file (ADR-0011),
with a readable path for messages: `/dev/disk/by-id/…`, or `/dev/disk/by-path/…` when the disk has no by-id link.
`apply` resolves `storage.disk` from the config, reads that disk's identifier and compares it with the state's, so a
name that now points to another disk fails with a clear error instead of passing a string comparison.
`storage.disk` is therefore left out of the install snapshot (ADR-0003, ADR-0011): replacing `/dev/sda` with the
by-id path of the same disk is not a change.

**keystone records no other UUID.** The roles keep reading the UUIDs of the LUKS containers and the swap from the
devices, at install and in `apply`, so the kernel command line and crypttab always match the devices there are.

**A `storage.disk` that isn't a `/dev/disk/by-id` or `/dev/disk/by-path` link gets a warning**, since anything else
can name another disk after a reboot: a kernel name like `/dev/sda`, `/dev/nvme0n1` or `/dev/mmcblk0`, or a link that
changes on every boot (`by-diskseq`) or that the install wipes (`by-uuid`). `apply` is safe either way, since it
compares the partition table identifier; the risk is a later install from the same config, e.g. a reinstall, wiping
whatever disk the name points to then. The warning shows the stable path to use instead: by-id, or by-path when there
is no by-id. A disk with neither gets no warning, since there is no better name to offer. `keystone init` writes the
path the warning would offer directly.

## Consequences

- Identifying the disk works for any disk keystone partitioned, with or without a serial, and needs one probe.
- A LUKS container or swap recreated by hand gets its new UUID written by the next `apply`; only `/etc/fstab`,
  written once at install, keeps the old one.
- Changing the partition table identifier by hand, or cloning the disk, changes or duplicates its identity:
  `apply` then refuses the disk, or can't tell the clones apart.
