# keystone

Declarative Arch Linux configuration, using Ansible as the execution engine. Think NixOS for Arch: the user
keeps their system config in a git repo, and keystone makes the machine match it.

Two lifecycles (see `docs/development/decisions.md` D-001):

| Command | Runs on | What it does |
|---------|---------|--------------|
| `keystone install --host <h> <repo>` | Arch live ISO, once | Partition disks, pacstrap, apply the system config in a chroot, record state |
| `keystone apply` | The installed system, repeatedly | Pull the repo, refuse install-time changes, show a plan, converge the system |
| `keystone validate <repo>` | Anywhere | Schema (+ live-system) validation, no changes |

keystone is **one Python package**. The Ansible content in `keystone/ansible/` is package data, versioned with the
Python code. Python decides *what* to do (validate, plan, diff); Ansible does it.

**Status:** in transition from a one-shot installer to the install/apply model. Some code still reflects the old
design (a single `config.yml`, system roles that only run inside the ISO's chroot). Check `docs/development/roadmap.md` before assuming a
feature exists or building on legacy code.

## Where to look

- `docs/development/architecture.md`: modules, config contract conventions, execution contexts, state file, secrets, and
  ansible-runner gotchas. Read the relevant section before changing that area.
- `docs/development/decisions.md`: numbered design decisions (D-001…). Don't contradict one silently; propose superseding it.
- `docs/development/roadmap.md`: phases and checklists. Tick items off as they land.
- `.claude/rules/`: Python and Ansible rules, loaded automatically for matching files.
- `.claude/hooks/ruff.sh`: runs `ruff check --fix` and `ruff format` after every `.py` edit; unfixable lint errors are
  reported back so they get fixed in the same turn.

## Commands

```bash
poetry install                              # dev environment
poetry run ruff check --fix . && poetry run ruff format .
poetry run pytest                           # unit tests (no real hardware needed)
poetry run ansible-lint keystone/ansible
poetry run keystone validate <repo-or-file> # CLI from the dev venv

./sandbox.sh --from cd --uefi               # boot the test VM from the ISO (also --bios, --reset-disk)
# inside the VM: mount the repo via 9p and run bootstrap.sh, see .mounting-command.sh
```

## Definition of done

A change is done when:

1. `ruff check`, `ruff format --check`, `pytest` and `ansible-lint` pass.
2. New validation rules and `plan.py` branches have tests.
3. Ansible changes are idempotent: a second run reports no changes. Verify in the VM when the change touches
   disks, boot or chroot behaviour, and say so if you could not.
4. `docs/` is updated when behaviour, a convention or a decision changes. The roadmap checklist reflects reality.

## Working together

- **Be direct.** If existing code is non-idiomatic, inefficient or wrong, say so explicitly, even if nobody
  asked. The goal is the best result, not validation.
- **Present trade-offs** when there are several valid approaches, with a recommendation. Don't pick silently.
- **Ask one focused question** when a request is ambiguous, before writing code.
- **Verify empirically.** Run the tool, read the library source or test it in the VM rather than asserting
  behaviour from memory. Several decisions in this project came from checking what a tool actually does.
- **Flag problems you notice** in surrounding code, even outside the task's scope. Don't fix them unasked.
- The user writes in Spanish. Reply in Spanish; code, comments, commit messages and `docs/` stay in English.

## Code principles

- Clarity over cleverness. If a simpler construct does the same job, use it.
- No duplication. Logic used twice belongs in a helper (Python) or a role variable/task file (Ansible).
- Don't over-modularize. The project should feel like one connected machine. A module for one function used in
  one place is worse than a helper next to its caller.
- Handle cases, don't silence them. An explicit, legible failure beats a `# type: ignore` or a swallowed error.
- Anything destructive (partitioning, removals, `post_install_script`) goes through an explicit plan-and-confirm
  gate.
- Secrets never land in the repo, on a command line, or in logs.

## Commits

Conventional Commits, imperative mood, capitalized subject (matches the existing history):

```
feat: Add install snapshot comparison to apply
fix: Gate env var checks behind schema_only
refactor: Move hostname task into context-agnostic system role
test: Cover LVM + LUKS partition plan
docs: Record managed-only removal decision
```

Breaking changes get a `!`: `feat!: Split config into install.yml and system.yml`. Suggest a commit message at
the end of each logical change. Don't commit unless asked.
