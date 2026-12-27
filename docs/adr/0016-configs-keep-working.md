# ADR-0016: A new keystone release keeps existing configs working

Date: 2026-12-27

Discussion: [#115](https://github.com/jcorgue/keystone/issues/115)

## Status

Accepted

## Context

keystone is updated with the rest of the system, so a config repo meets new versions of it without anyone choosing to.
The manifest declares two requirements (ADR-0006): the `keystone` versions the repo works with, and the
`schema_version` it is written in. A range with an upper bound (`>=0.1,<0.2`) makes every repo guess which future
release will break it, which only keystone knows, and refuses all of them at each release, whether the format changed or
not.

Users don't install every release: one can go from 0.4 to 0.7. And `apply --ref` applies old commits (ADR-0008), written
in the format of their time.

Alternatives discarded:

- **An upper bound by default.** Every release breaks every repo.
- **Each release lists the versions it is compatible with.** The same result as a lower bound, with a list to maintain.
- **Reading an old schema for one more release.** Whoever skips that release never sees the warning.
- **Only warning about unknown fields**, so an older keystone could read a newer config. An unknown field is usually a
  typo: `encyption` would install the disk unencrypted, with a warning. And an older keystone would apply half of the
  config as if it were all of it.

## Decision

**A config that works keeps working, and keeps meaning the same, after keystone is updated.** Each field of the manifest
says one thing:

- **`keystone` is a minimum**: `>=0.1`, the first version with everything the repo uses. `init` writes no upper bound; a
  user may add one.
- **`schema_version` is the only sign of an incompatible format.** It goes up when a config that works today would stop
  being valid or mean something else.

| Change in keystone | New schema? |
|--------------------|-------------|
| Rename or remove a field or a value | Yes |
| Change a default | Yes: nothing fails, but the system changes |
| Reject something that used to work | Yes |
| Add an optional field | No |
| Add a required field | Yes |
| Reject something that already failed when it was applied | No, it is a fix |
| Change what a value installs without changing its meaning, e.g. the packages of `gnome` | No, but it goes in the changelog, and the plan shows it |

**A new optional field that isn't declared leaves the system as it was before the field existed.** Its default is
usually null (`browser`, when keystone installed none), but it is the value keystone already applied when there was one
(`filesystem: ext4`). What keystone recommends for new machines goes in the templates, written out, never in a default.

**New fields are optional.** A required one would break every config that doesn't have it. If some value leaves the
system as it was, that value is the default and the field needn't be required; if none does, only the user can give it,
and no converter can help. A field may be required inside a new optional block (`vpn.server`): only who declares the
block has to give it.

**An unknown field is an error**, which says that it may be a typo or a field of a keystone newer than the installed
one.

**Old schemas are read for as long as the major version lasts.** keystone converts an old config in memory, one schema
at a time, and applies it as usual:

- A converter writes the old default when a default changed and the config didn't declare the field.
- Every command that reads the repo warns that its schema is old, with a link to the migration guide. The warning blocks
  nothing.
- Each schema has a guide with every change and what to write instead, and a sample config in the tests.
- `keystone migrate` rewrites the repo in the current schema, with the same converters. The user reviews and commits the
  result ([#162](https://github.com/jcorgue/keystone/issues/162)).
- Support for an old schema is only dropped in a major release.

**Removing a field or a value without a replacement is the last resort.** There is nothing to convert it to, so the
configs that use it break: keystone avoids it, and when there is no other way, it takes a new schema and an error that
says what was removed and why. Configs that don't use it aren't affected.

All of this binds from the first release. Until then the schema stays at 1 and changes freely.

## Consequences

- Updating keystone doesn't force anyone to touch their config repo.
- The burden moves from the users to keystone: a change that breaks configs without a new schema is a bug.
- One converter per schema to maintain, and the defaults can't change on a whim.
- A repo that uses a new field with an old `keystone` minimum fails on a machine with an older keystone as an unknown
  field. Raising the minimum turns it into a version error.
- A schema change that touches the install config also raises the state's `state_version` (ADR-0011).
