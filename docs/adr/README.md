# Architecture Decision Records

Short records of the decisions that shape keystone, in the format described by
[Michael Nygard](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions): context, decision,
consequences. They explain *why* the project is the way it is, which the code alone can't.

## Rules

- One decision per file: `NNNN-short-slug.md`, numbered sequentially. Refer to them as `ADR-NNNN`.
- To add one, copy [0000-template.md](0000-template.md), take the next number, and add it to the index below.
  Discussion happens in a GitHub issue (label `design`); the ADR records the outcome.
- **Accepted ADRs are not rewritten.** To change a decision, write a new ADR and set the old one's status to
  `Superseded by ADR-NNNN`. The old file stays, so the history of the decision is kept.
- Small clarifications that don't change the decision may be edited in place; note them in the `Date` line.
- An ADR may defer part of a decision ("Deferred: …" in Consequences). When it is settled, the new ADR says which
  deferred item it resolves, and the old ADR's item gets a pointer (`→ resolved in ADR-NNNN`). The old ADR stays
  `Accepted`: it was completed, not replaced. Only a decision that contradicts an ADR supersedes it.

## Index

| ADR | Title | Status |
|-----|-------|--------|
| [0001](0001-two-lifecycles.md) | Two lifecycles: `install` and `apply` | Accepted |
| [0002](0002-multi-host-config-repo.md) | The config lives in a user-owned git repository, multi-host | Accepted |
| [0003](0003-immutable-install-config.md) | Install-time config is immutable after install | Accepted |
| [0004](0004-managed-only-removal.md) | Removal semantics: managed resources only | Accepted |
| [0005](0005-secrets-from-env-vars.md) | Secrets come from environment variables | Accepted |
| [0006](0006-aur-distribution-and-version-pinning.md) | Distribution: AUR package; the repo pins the keystone version | Accepted |
| [0007](0007-ext4-first-rollback-deferred.md) | ext4 for the first release; rollback deferred | Accepted |
| [0008](0008-machine-local-config-and-read-only-mirror.md) | Machine-local config in `/etc/keystone`; read-only mirror | Accepted |
