# Architecture Decision Records

Short records of the decisions that shape keystone, in the format described by
[Michael Nygard](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions): context, decision,
consequences. They explain *why* the project is the way it is, which the code alone can't.

## Rules

- One decision per file: `NNNN-short-slug.md`, numbered sequentially. Refer to them as `ADR-NNNN`.
- To add one, copy [0000-template.md](0000-template.md), take the next number, and add it to the index below.
  Discussion happens in a GitHub issue (label `design`); the ADR records the outcome.
- An ADR records only what is decided. What is still open stays in its issue, not in a "Deferred" or "Open questions"
  section.
- Discarded alternatives go in **Context**, with the reason. **Consequences** only covers what follows from the
  decision.
- **Until the first release, ADRs are edited in place** when a decision changes, so each one reads as what is decided
  now. The `Date` stays the original one: the history is in the commits.
- **After it, accepted ADRs are not rewritten.** To change a decision, write a new ADR and set the old one's status to
  `Superseded by ADR-NNNN`. The old file stays, so the history of the decision is kept.

## Index

| ADR | Title | Status |
|-----|-------|--------|
| [0001](0001-two-lifecycles.md) | Two lifecycles: `install` and `apply` | Accepted |
| [0002](0002-multi-host-config-repo.md) | The config lives in a user-owned git repository, multi-host | Accepted |
| [0003](0003-immutable-install-config.md) | Install-time config is immutable after install | Accepted |
| [0004](0004-managed-only-removal.md) | Removal semantics: managed resources only | Accepted |
| [0005](0005-secrets-encrypted-in-the-repo.md) | Secrets are encrypted in the config repo | Accepted |
| [0006](0006-aur-distribution-and-version-pinning.md) | Distribution: AUR package; the repo declares the keystone it needs | Accepted |
| [0007](0007-ext4-first-rollback-deferred.md) | ext4 for the first release; rollback deferred | Accepted |
| [0008](0008-machine-local-config-and-read-only-mirror.md) | Machine-local config in `/etc/keystone`; read-only mirror | Accepted |
| [0009](0009-first-install-with-keystone-init.md) | First install without a repo: `keystone init` | Accepted |
| [0010](0010-self-contained-package.md) | The package ships its own Python and pinned dependencies | Accepted |
| [0011](0011-install-state.md) | The state file records what keystone did | Accepted |
| [0012](0012-installed-disk-identity.md) | The installed disk is identified by its partition table identifier | Accepted |
| [0013](0013-system-and-user-scopes.md) | Two scopes: `apply` runs as root, the user's part runs as the user | Accepted |
| [0014](0014-apply-never-upgrades.md) | `apply` installs packages without upgrading the system | Accepted |
| [0015](0015-converging-a-running-system.md) | What `apply` does on a running system | Accepted |
| [0016](0016-configs-keep-working.md) | A new keystone release keeps existing configs working | Accepted |
| [0017](0017-user-configuration.md) | The user's configuration: files and dconf keys under `home` | Accepted |
| [0018](0018-secrets-at-runtime.md) | Secrets reach Ansible in an encrypted file under `/run` | Accepted |
