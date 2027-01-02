# keystone

Declarative Arch Linux configuration, using Ansible as the execution engine. Think NixOS for Arch: the user
keeps their system config in a git repo, and keystone makes the machine match it.

Two lifecycles (see [ADR-0001](docs/adr/0001-two-lifecycles.md)):

| Command | Runs on | What it does |
|---------|---------|--------------|
| `keystone init [--host <h>] [path]` | Arch live ISO or anywhere | Generate a committed config repo from the templates, asking only what can't be detected |
| `keystone init --manifest-only [path]` | Anywhere | Write only the manifest (`keystone.yml`) in an existing repo |
| `keystone install --host <h> <repo>` | Arch live ISO, once | Partition disks, pacstrap, apply the system config in a chroot, record state |
| `keystone apply` | The installed system, repeatedly | Fetch the repo, refuse install-time changes, show a plan, converge the system |
| `keystone validate <repo>` | Anywhere | Schema (+ live-system) validation, no changes |

keystone is **one Python package**. The Ansible content in `keystone/ansible/` and the config repo templates in
`keystone/templates/` (the only source of the documented repo format) are package data, versioned with the
Python code. Python decides *what* to do (validate, plan, diff); Ansible does it.

**Status:** in transition from a one-shot installer to the install/apply model. Some code still reflects the old
design (system roles that only run inside the ISO's chroot, no `apply` yet). Check the [GitHub Project](https://github.com/users/jcorgue/projects/7) (issues grouped by
milestone) before assuming a feature exists or building on legacy code.

## Where to look

- `docs/development/architecture.md`: modules, config contract conventions, execution contexts, state file, secrets, and
  ansible-runner gotchas. Read the relevant section before changing that area.
- `docs/development/testing.md`: the sandbox VM and the integration tests, how they work and the pitfalls already
  found. Read it before changing `sandbox.sh`, `tests/fixtures/sandbox.py` or `tests/integration/`.
- `docs/adr/`: Architecture Decision Records (ADR-0001…). Don't contradict one silently: propose the
  change, and edit the ADR in place once it is agreed. After the first release, a new ADR supersedes it instead.
  Read the rules in `docs/adr/README.md` before writing or editing one.
- [GitHub Project #7](https://github.com/users/jcorgue/projects/7): the roadmap. One parent issue per phase, sub-issues per task, milestones per release
  goal. Reference the issue in commits (`Closes #N`) and move it to Done when it lands.
- `.claude/rules/`: Python (`python.md`), Ansible (`ansible.md`) and shell (`shell.md`) rules. Claude Code loads
  them automatically for matching files; other agents must read the relevant one before editing.
- `.claude/hooks/ruff.sh`: Claude Code runs `ruff check --fix` and `ruff format` after every `.py` edit; unfixable
  lint errors are reported back so they get fixed in the same turn. Other agents run the ruff command below.
- `.claude/hooks/pyright.sh`: Claude Code type checks the whole project after every `.py` edit under `keystone/`
  or `tests/`; errors are reported back the same way. Other agents run `pyright` themselves.
- `.claude/hooks/pytest.sh`: Claude Code runs the unit tests (without coverage) after every `.py` edit under
  `keystone/` or `tests/`; failures are reported back the same way. Other agents run `pytest` themselves.
- `.claude/hooks/session-start.sh`: Claude Code starts each session knowing the branch's issue and PR, and which
  sandbox VMs are running under `.test_environment/`. Other agents run the script with `CLAUDE_PROJECT_DIR` set to the
  repo's root.
- `.claude/agents/`: Claude Code subagents, both read-only. Claude Code runs them at these points without being asked,
  and checks what they report before acting on it. Other agents can follow the same files as instructions.
  - `integration-triage.md` finds out why an integration run failed, from its logs. Run it when one fails, in CI or
    locally; save a local run's pytest output to a file, to pass it on.
  - `rules-reviewer.md` checks a finished change against these rules, for stale references and for missing or outdated
    tests. Run it once per branch, before marking its PR ready, not on every commit.

## Commands

```bash
poetry install                              # dev environment
poetry run pre-commit install               # git hooks: lint, format, type check, tests, commit message checks
poetry run ruff check --fix . \
    && poetry run ruff format .             # lint, fixing what it can, and format
poetry run pyright                          # type check keystone/ and tests/
poetry run pytest                           # unit tests, fails under 90% coverage (no real hardware)
poetry run pytest -m integration --no-cov \
    tests/integration                       # installs in QEMU VMs (~30 min, KVM): before merging role, disk or boot
                                            # changes; docs/development/testing.md
poetry run ansible-lint keystone/ansible    # installs requirements.yml itself
poetry run shellcheck *.sh PKGBUILD \
    .claude/hooks/*.sh                      # lint the shell scripts
poetry run keystone validate --schema-only \
    --host test tests/fixtures/data/repo    # the CLI, from the dev venv
BUILDDIR=/tmp/kbuild PKGDEST=/tmp/kpkg \
    makepkg -sr                             # build the Arch package from this tree (ADR-0010); with Poetry in
                                            # ~/.local, prefix PATH=/usr/bin:$PATH so the export plugin is found

./sandbox.sh start --from cd --uefi --wait  # boot the test VM from the official ISO (also --bios, --reset-disk,
                                            # --display); downloads and verifies the ISO on first use
./sandbox.sh ssh                            # log in as root with the VM's own key (or: ./sandbox.sh ssh <command>)
./sandbox.sh stop
```

```bash
# Inside the VM: cloud-init has mounted this checkout read-only on /media/keystone and set KEYSTONE_SOURCE, so
# bootstrap.sh installs your working tree instead of downloading main. Then generate a repo for the VM (it asks
# a few questions and commits it) and install it.
/media/keystone/bootstrap.sh \
    && keystone init --host vm ~/keystone-config \
    && keystone install --host vm ~/keystone-config
# To change it first: edit ~/keystone-config/hosts/vm/config.yml and commit (install only accepts committed config):
git -C ~/keystone-config -c user.name=test -c user.email=test@localhost commit -qam Config
# To log in to the installed system later (./sandbox.sh start --from disk --uefi --wait), enable security.ssh with
# the key in .test_environment/id_ed25519.pub before installing, then: SANDBOX_SSH_USER=<user> ./sandbox.sh ssh
```

Host requirements, the other `sandbox.sh` options and running several VMs at once: `docs/development/testing.md`.

## Definition of done

A change is done when:

1. `ruff check`, `ruff format --check`, `pyright`, `pytest`, `ansible-lint` and `shellcheck` pass.
2. New or changed behaviour has tests: a new feature gets its own, a change updates the tests that cover it (not
   only until they pass), and removed behaviour takes its tests with it.
3. Ansible changes are idempotent: a second run reports no changes. Verify in the VM (the integration tests, or
   by hand) when the change touches disks, boot or chroot behaviour, and say so if you could not.
4. Every reference to changed behaviour is updated in the same change: `docs/`, `AGENTS.md`, `.claude/rules/`,
   the templates, comments, docstrings, error messages and help text. Search the repo for the old name, path or
   behaviour before calling it done. The related issue is closed or updated.
5. What a user needs to know, and neither the CLI help nor the templates tell them, is noted in a sub-issue of the
   documentation epic ([#83](https://github.com/jcorgue/keystone/issues/83)): one per guide, extending it if it
   already exists. This applies to design decisions too, as soon as they are taken.

## Working together

- **Be direct.** If existing code is non-idiomatic, inefficient or wrong, say so explicitly, even if nobody
  asked. The goal is the best result, not validation.
- **Present trade-offs** when there are several valid approaches, with a recommendation. Don't pick silently.
- **Ask one focused question** when a request is ambiguous, before writing code.
- **Verify empirically.** Run the tool, read the library source or test it in the VM rather than asserting
  behaviour from memory. Several decisions in this project came from checking what a tool actually does.
- **Flag problems you notice** in surrounding code, even outside the task's scope. Don't fix them unasked.
- Code, comments, commit messages and `docs/` are written in English.

## Code principles

- Clarity over cleverness. If a simpler construct does the same job, use it.
- No duplication. Logic used twice belongs in a helper (Python) or a role variable/task file (Ansible).
- Don't over-modularize. The project should feel like one connected machine. A module for one function used in
  one place is worse than a helper next to its caller.
- Handle cases, don't silence them. An explicit, legible failure beats a `# type: ignore` or a swallowed error.
- Anything destructive (partitioning, removals) goes through an explicit plan-and-confirm
  gate.
- Secrets never land in the repo in plaintext, on a command line, or in logs.
- Comments, docstrings and tests describe what the code does now. When behaviour changes or is removed, delete
  what referred to it instead of noting that it's gone: until the first release there is no old behaviour anyone
  knows, and history lives in the commits. Explaining why the current design is as it is stays.
- No TODOs in the code: what is left to do goes in an issue, which a comment may link.
- Code that isn't obvious (a workaround, a limit, a decision with discarded options) says why in its comment and links
  the issue or ADR that holds the full context. The comment must stand on its own; the link adds the details.
- Link an issue by its full URL in code and in repo files (`https://github.com/jcorgue/keystone/issues/97`; in
  Markdown, `[#97](https://github.com/jcorgue/keystone/issues/97)`). A bare `#97` is plain text there; it only
  links itself in commits, PRs and issues.

## Commits

Conventional Commits:

- Subject: imperative, capitalized, no trailing period, **≤ 50 characters including the type prefix**.
- Optional scope after the type: the one area the commit touches, lowercase, e.g. a module (`plan`, `repo`,
  `contract`), a role (`pacstrap`), or `adr`, `bootstrap`, `vscode`. Omit it when the change spans several
  areas or is project-wide.
- Blank line, then a body wrapped at **72 columns** explaining *what* and *why*, not *how*. Keep it short; omit
  it when the subject says everything.
- Reference the issue in the body (`Closes #18`, `Refs #43`).
- One kind of change per commit. Documentation that accompanies a code change (`docs/`, `.claude/rules/`,
  `AGENTS.md`) goes in its own `docs:` commit right after it, and fixes a new tool or hook applies to unrelated
  files go in their own `style:` commit.

```
feat: Add install snapshot comparison to apply
fix(contract): Gate env var checks behind schema_only
refactor(network): Make hostname task portable
test(plan): Cover LVM + LUKS partition plan
docs(adr): Record managed-only removal decision
```

Breaking changes get a `!`, after the scope if there is one: `feat!: Split config into install and system`,
`feat(contract)!: Rename storage.layout`. Suggest a commit message at the end
of each logical change. Don't commit unless asked.

When committing several changes in a row, make **one commit per command** and check its exit code before staging
the next. A commit that fails a hook (e.g. a 51-character subject) leaves its files staged, and a chained next
commit silently takes them in. Don't hide the exit code behind a pipe (`git commit … | grep`).

Never skip a hook (`SKIP=<hook>`, `--no-verify`), even if the editor hooks already passed: pre-commit checks the
exact staged content. If a hook fails for an unrelated reason, report it instead of skipping it.

## Branches and PRs

`main` is protected: it only changes through PRs that are up to date with it and whose `lint-and-unit-tests` checks
and `Integration results` pass, and it keeps a linear history. Never commit on `main`; check the current branch
before committing.

- Work on a branch per issue, named after its number (`fix/96-duplicate-lv-names`); external contributions
  always do. While the roadmap is organised in phases, the maintainer works on a branch per phase
  (`feat/p3-contract-split-and-repo-loading`). Open the PR early
  (as a draft) so CI and the coverage comment run on every push, and mark it **Ready for review** once the work
  is finished and the checks pass. A draft PR is not reviewed or merged.
- Commits on the branch follow the rules above, and `Closes #N` closes the issue once the PR is merged.
- Own branches land with **Rebase and merge**, which keeps every commit. External contributions land with
  **Squash and merge**, with a Conventional Commit as the squashed message.
