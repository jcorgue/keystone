# ADR-0002: The config lives in a user-owned git repository, multi-host

Date: 2026-12-05

Discussion: [#114](https://github.com/jcorgue/keystone/issues/114),
[#53](https://github.com/jcorgue/keystone/issues/53)

## Status

Accepted

## Context

keystone needs a single source of truth for a machine's configuration that is versioned and reviewable. Many users own
more than one machine, with much of their configuration in common, and changing the repo layout later would break every
user's repo.

What makes some config immutable after the install is the snapshot in the state (ADR-0003), not the file it is written
in, so keystone has no reason to impose how a host is split into files.

Alternatives discarded:

- **Two fixed files per host**, one for the install and one for the system. It forces one layout on everybody and
  protects nothing.
- **Lists replaced by the host's**, like any other value. Adding one package to a machine would mean copying the whole
  shared list, which is what sharing it avoids.
- **The last import wins** when two files of a host set the same value. The result would depend on the order of the
  imports, and a value left behind in a file would go unnoticed.

## Decision

keystone follows GitOps: the config repository is a **git** repository and the single source of truth. Every
change to a machine is a commit, and what keystone applies is always a commit, never uncommitted edits. That is what
makes every change reviewable, every system traceable to a commit, and a rollback a `git revert`. keystone therefore
refuses a directory that isn't a git repository, and `install` refuses uncommitted changes (ADR-0009); `apply` gets the
same guarantee from the mirror (ADR-0008).

A config repository is mandatory; an ad-hoc local file is not the primary flow. The repository layout supports
several hosts from day one, even if a user only has one:

```
<repo>/
├── keystone.yml              # repo-wide: schema_version, required keystone version
├── keystone-key.yml          # the keys of its secrets, if it has any (ADR-0005)
└── hosts/
    ├── common/               # optional: shared by every host
    │   └── config.yml
    └── <host>/
        └── config.yml        # the only required file of a host
```

**Each host is one config, in as many files as the user wants.** `config.yml` may list others under `imports:`, which
may import more:

- A path is relative to the file that imports it and has to resolve inside `hosts/`. Anything else is refused: what
  keystone applies has to be in the commit.
- An import cycle is an error. A file imported from several places is read once.
- The same key twice in one file is an error: YAML parsers keep the last one, and a section would be lost in silence.
- An imported file may be empty, so that everything in it can be commented out. A host's `config.yml` may not.
- `config.yml` itself can't be a symlink to something outside `hosts/` either.
- Several hosts may import the same file, to share it only among them.

**`hosts/common` is the starting point of every host.** It is loaded without importing it, may be split with `imports:`
too, and needn't be a complete config: only the result is validated. Its `config.yml` may even be empty, but not
missing: the rest of the directory would be ignored without a word. `common` is therefore not a valid name for a host.

**How the files are combined:**

| | The same list in two places | The same single value in two places |
|---|---|---|
| `common` and the host | Added up | The host's wins |
| Two files of the same host, or of `common` | Added up | Error that names both files |

Sections are combined key by key. A list that adds up drops the repeated elements. A `null` is a value like any other: a
host can use it to undo one of `common`.

**Errors name the file a value comes from**, not only its path in the config (`storage.partitions.home` in
`hosts/laptop/storage.yml`).

`install` always requires `--host` (on the ISO the hostname is `archiso`, so it can't select anything).

Where the repo lives on the installed system and how `apply` selects a host: see
[ADR-0008](0008-machine-local-config-and-read-only-mirror.md).

## Consequences

- Multi-host is cheap to support now and expensive to retrofit.
- A user with one machine only needs one file, and can split it later without changing what it means.
- The order of the imports doesn't matter.
- A host can't remove an element from a list of `common`: something that not every machine wants isn't common, and goes
  in a file that the others import.
- `common` can hold install config too. Changing it there affects every machine that uses it, and those already
  installed refuse it (ADR-0003).
