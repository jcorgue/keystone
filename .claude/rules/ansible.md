---
paths:
  - "keystone/ansible/**"
---

# Ansible rules

Code must pass `ansible-lint` (config: `.ansible-lint`).

## Idempotency

- Tasks are idempotent **by design**: a second run with the same config reports zero changes.
- Prefer a proper module over `command:`/`shell:` whenever one exists (`community.general.pacman`,
  `ansible.builtin.lineinfile`, `ansible.posix.mount`, `community.crypto.luks_device`, ...).
- Every `command:`/`shell:` task sets an explicit `changed_when:`, unless it is guarded by `creates:`/`removes:`:
  a command whose effect is a file uses `creates:`, which skips it once the file exists and reports a change only
  when it runs. Set `failed_when:` whenever the return code alone is not the right signal. `changed_when: true` is
  only acceptable behind a guard that skips the task once its effect exists (`stat` + `when:`), where `creates:`
  doesn't fit.
- Never swallow failures with a `rescue:` that only prints. A declared resource that can't be applied fails
  the run.
- A handler is lost if the run stops before it or if it fails itself: the next run doesn't notify it again. Use one only
  for what a later run recovers or the system can do without. Enabling a service is a task, and what matters on the
  next boot is a task that checks its result (ADR-0015).

## Execution contexts

See `docs/development/architecture.md` § Execution contexts.

- ISO-only roles (`setup_disks`, `pacstrap`) may use `system_root`.
- Each section of the config but `storage` has one role, named after it (`system`, `network`, `packages`, `desktop`,
  `security`): a new setting goes in the role of its section. Installing and booting (`setup_disks`, `pacstrap`,
  `boot`) are named for what they do. See `docs/development/architecture.md` § Roles.
- System roles must run unchanged through the chroot connection (install) and the local connection (apply): use
  real target paths (`/etc/...`), never `{{ system_root }}`, and never shell out through `arch-chroot`.
- Disk partitioning is the only destructive step and stays confined to the `setup_disks` role.

## Tags

- Each role has one tag, its name, set on the role in `site.yml`, never inside the role. `install --from` and
  `--skip-role` read them.
- `always` only for guards that no filter may skip.
- No other tags until a CLI flag reads them. See `docs/development/architecture.md` § Roles.

## Variables

- The config arrives as a single namespaced variable, `keystone`, every string in it unsafe (never templated). Read
  user values from it, never from the inventory. Don't re-derive in Jinja what `plan.py` already computes: complex
  logic belongs in Python, where it is tested.
- Where a value lives depends on whether it changes with the config or the machine:
  - A **decision**, a value built from the config, the firmware or the hardware (which packages, hooks,
    parameters, devices), comes from `plan.py`.
  - A **mechanism** of the role, the same for every config (a path, a command, a file name, GRUB's bootloader id),
    stays in the role's `vars/main.yml`.
  - A `when:` on a value `plan.py` decided (`when: keystone.is_boot_efi`) is fine: it picks what to apply and builds
    no value.
- `plan.py` passes data, never Jinja or a formatted command line: a list of packages, not a string with
  `{{ ... }}` or joined with spaces. The role formats it for the module or command that uses it.
- A command that takes a config value passes it in `argv:`, never in a command line: `command:` splits its line with
  shell quoting, so a quote or a space in the value (an SSID) breaks it.
- A config value that names a file, or goes in a file with its own escaping (a NetworkManager key file), is escaped
  in `plan.py`, by a tested helper: the role writes what it gets.
- Role-internal variables are prefixed with `_` and live in the role's `vars/main.yml`.
- Secrets never arrive via extravars or the environment. Read them from `keystone_secrets` (see
  `docs/development/architecture.md` § Secrets and ansible-runner) and mark consuming tasks `no_log: true`.

## Style

- Fully qualified collection names (`ansible.builtin.copy`, not `copy`).
- Single-quoted strings. Double quotes only where YAML needs them: an escape such as `\n`, or a value that contains
  a single quote.
- `ansible.builtin.import_tasks` for static composition; one concern per task file.
- Task names describe the resulting state ("Ensure paru is installed"), not the action taken.
