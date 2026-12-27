# ADR-0014: `apply` installs packages without upgrading the system

Date: 2026-12-27

Discussion: [#101](https://github.com/jcorgue/keystone/issues/101)

## Status

Accepted

## Context

Arch only supports a system whose packages all come from the same moment. Installing a package from refreshed databases
on a system that wasn't upgraded is a partial upgrade: the new package may need newer libraries than the installed ones,
or bring a newer library that breaks the programs already there. pacman doesn't always notice, since many packages
depend on a library without saying which version.

`apply` installs packages on systems that may not have been upgraded for weeks, so it has to choose which moment they
come from. Arch's mirrors keep only the latest version of each package. Measured on a machine whose databases were 7
days old: 18 % of the packages in `core` and `extra` had changed or gone since. Of 20 of those taken at random, the
mirror had none and the [Arch Linux Archive](https://archive.archlinux.org), Arch's own, had them all.

Alternatives discarded:

- **Upgrade the system on every `apply`.** Changing the hostname could bring a new kernel, and a second `apply` would
  report changes whenever the mirrors published something.
- **Upgrade only when a package is missing.** Consistent, but adding one small package could upgrade hundreds, at a
  moment the user didn't choose.
- **Refuse to install unless the system is up to date.** On Arch something is almost always pending.
- **Keep keystone's own copy of the databases.** When the user upgrades with pacman, the system would move on and the
  copy wouldn't. pacman already keeps the databases, and they move with the system.

## Decision

**The user decides when the system is upgraded; `apply` never does.** It neither refreshes pacman's databases nor
upgrades packages.

- **`apply` installs what is missing from the databases the system already has** (`/var/lib/pacman/sync`), so a new
  package comes from the same moment as the installed ones.
- **Packages are downloaded from the configured mirrors, and from the Arch Linux Archive when they no longer have that
  version.** pacman checks the signature in both cases.
- **If the databases are newer than the system**, e.g. after a `pacman -Sy` without `-u`, `apply` refuses to install
  packages and asks the user to finish the upgrade. With nothing to install, it runs as usual.
- **If a package isn't in the databases**, `apply` fails before changing anything and says that the system may need an
  upgrade first: the package can be newer than the databases.
- **keystone has no upgrade command.** The databases are pacman's own, so after a `pacman -Syu` the next `apply` already
  installs from the new ones.

## Consequences

- Adding a package installs that package and its dependencies, nothing else. A second `apply` changes nothing.
- `apply` never does a partial upgrade.
- keystone depends on the archive being available, for the packages the mirrors have dropped.
- On a system that isn't upgraded, new packages are old versions too, with the security problems fixed since.
- Packages from the AUR have no archive: `paru-bin` is always the latest, and may not start on a system with an older
  pacman. The `packages` role already checks it.
- The config chooses which packages are installed, not their versions. Fixing one package's version while the rest move
  is a partial upgrade too. What can be fixed is the moment of the whole system, by a date of the archive:
  [#54](https://github.com/jcorgue/keystone/issues/54).
