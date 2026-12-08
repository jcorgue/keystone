# ADR-0002: The config lives in a user-owned git repository, multi-host

Date: 2026-12-05, updated 2026-12-06 (repo location and host selection moved to ADR-0008), 2026-12-08 (GitOps
as the reason the repo must be git)

## Status

Accepted

## Context

keystone needs a single source of truth for a machine's configuration that is versioned and reviewable. The
previous design read a single ad-hoc `config.yml`. Many users own more than one machine, and changing the repo
layout later would break every user's repo.

## Decision

keystone follows GitOps: the config repository is a **git** repository and the single source of truth. Every
change to a machine is a commit, and a machine only ever reflects one commit of the branch it follows, never
uncommitted edits. That is what makes every change reviewable, every system traceable to a commit, and a rollback
a `git revert`. keystone therefore refuses a directory that isn't a git repository, and `install` refuses
uncommitted changes (ADR-0009); `apply` gets the same guarantee from the mirror (ADR-0008).

A config repository is mandatory; an ad-hoc local file is not the primary flow. The repository layout supports
several hosts from day one, even if a user only has one:

```
<repo>/
├── keystone.yml              # repo-wide: schema_version, required keystone version
└── hosts/
    └── <hostname>/
        ├── install.yml       # install-time, immutable after install (see ADR-0003)
        └── system.yml        # convergent, applied on every `keystone apply`
```

`install` always requires `--host` (on the ISO the hostname is `archiso`, so it can't select anything).

Where the repo lives on the installed system and how `apply` selects a host: see
[ADR-0008](0008-machine-local-config-and-read-only-mirror.md).

## Consequences

- Multi-host is cheap to support now and expensive to retrofit.
