# ADR-0015: What `apply` does on a running system

Date: 2026-12-27

Discussion: [#156](https://github.com/jcorgue/keystone/issues/156)

## Status

Accepted

## Context

During `install` the system roles run in a chroot where nothing is running, and the first boot picks everything up.
`apply` runs the same roles on a system in use:

- **Services** that are only enabled don't start, nor read a changed configuration, until the next boot. Restarting some
  of them interrupts the user: the display manager closes the graphical session.
- **Passwords** can be changed with `passwd` between two runs, so the system and the config may disagree.
- **A run can fail halfway.** A handler that didn't run, or that failed, isn't notified again: the task that notified it
  finds nothing to change, and the next run ends without errors nor the handler's work.

Alternatives discarded:

- **Restarting every service whose configuration changed.** It would close sessions and drop connections.
- **Setting passwords only when the account is created**, NixOS's default. A password changed in the config would never
  be applied.
- **Only `force_handlers`.** It runs the notified handlers when a later task fails, but one that fails itself is still
  lost.
- **No handlers at all, a check of the real state for each.** Safe, but more code than most cases need.

## Decision

**`apply` applies at once what doesn't interrupt the user, and says what needs a reboot. keystone never reboots the
machine.** Each role decides for the service it manages:

| Service | When it is declared | When its configuration changes |
|---------|---------------------|--------------------------------|
| `sshd` | Enabled and started | Validated, then restarted: open sessions survive |
| NetworkManager | Already running | The new profile is loaded; no restart, and the active connection isn't changed |
| Display manager | Enabled only | Never touched: it needs a reboot |

Kernel parameters and the initramfs are written by the run and used from the next boot, so they need a reboot too.

**The config decides the passwords**, the user's and root's. `apply` replaces one that differs from the config, and the
plan says so before the confirmation, without showing any hash. An empty `root_password` locks root's password.

**And the Wi-Fi passphrase.** One changed in NetworkManager is replaced too, which can break the next connection if the
repo has an old one: the plan warns, and says how to keep the current one (`keystone secret set`, ADR-0005).

**Nothing a failed run left undone stays undone silently:**

- Enabling and starting a service is a task of its own, never a handler of the task that installs the package.
- Handlers are for what a later run can recover or the system can do without (restarting `sshd`, generating the locale),
  and the play sets `force_handlers`, so they run even when a later task fails.
- The initramfs is a task that checks the result: it is generated again when the image is older than `mkinitcpio.conf`.

## Consequences

- Changing `security.ssh.ssh_port` takes effect at once: the next connection has to use the new port. The plan warns.
- A service disabled by hand is enabled again by the next `apply`.
- A password changed with `passwd` lasts until the next `apply`. Changing it for good means changing it in
  the repo, with `keystone secret set --hash` (ADR-0005).
- `apply --ref` applies the passwords of that ref too (ADR-0008).
- The roles still run in both contexts: in the chroot, services can only be enabled.
- What the config no longer declares, such as a service to disable, is ADR-0004's.
