# ADR-0010: The package ships its own Python and pinned dependencies

Date: 2026-12-19

Discussion: [#47](https://github.com/jcorgue/keystone/issues/47)

## Status

Accepted

## Context

keystone is distributed as an AUR package and installed on the target during `install` (ADR-0006). It must keep
working on a rolling system it upgrades itself: `apply` may run `pacman -Syu`
([#101](https://github.com/jcorgue/keystone/issues/101)), and a keystone that an upgrade breaks can't repair the
machine it manages.

An Arch package normally depends on the Python packages in the official repos, one version of each, shared by the
whole system. Those versions follow upstream, not keystone's tests. On 2026-12-19 the repos already shipped
versions outside the ranges in `pyproject.toml` (ansible 15, typer 0.29, rich 15), and `ansible-runner` isn't in
them at all.

What other AUR packages do (research in [#47](https://github.com/jcorgue/keystone/issues/47)):

- **System packages** (aider-chat, salt, sabnzbd): their comments show the application breaking when Arch
  upgrades a dependency, and the maintainer patching it after the fact.
- **A virtualenv on the system Python** (paperless-ngx-venv, mealie, pgadmin4-server, sslyze): the dependencies
  are pinned, but the virtualenv is built for one Python version (`lib/python3.14/`, extensions compiled for its
  ABI). Every Python upgrade in Arch breaks it until the package is rebuilt; mealie pins `python<3.15` in `depends`
  instead, which holds back the Python upgrade of the whole system.
- **Its own interpreter in the package** (superset-venv, aider-chat-venv): a standalone CPython
  ([python-build-standalone](https://github.com/astral-sh/python-build-standalone)) installed with uv into the
  package, and a virtualenv on it. Nothing the system upgrades is shared. Neither installs from a lock file, so
  their dependencies still resolve version ranges at build time.

## Decision

**The keystone package is self-contained: its own Python interpreter and a virtualenv with the exact
dependency versions of `poetry.lock`.** It depends on no Python package from the Arch repos, nor on the system
Python.

```
/usr/lib/keystone/
├── python/          # standalone CPython, the version keystone is tested with
└── venv/            # keystone + the dependencies, exactly as in poetry.lock
    └── bin/         # keystone, ansible-playbook, ...
/usr/bin/keystone    # symlink to /usr/lib/keystone/venv/bin/keystone
```

- **Interpreter.** uv installs a python-build-standalone CPython into the package, at the version the release was
  tested with, inside `requires-python`. The build forces managed interpreters only, so a system Python is never
  picked up.
- **Dependencies.** Installed from `poetry.lock`, with hashes, never by resolving the ranges in `pyproject.toml`:
  every machine runs the versions CI tested.
- **Paths.** The tree is built under makepkg's `$pkgdir`; references to `$pkgdir` left in files and symlinks are
  rewritten to their final path before packaging. `/usr/lib`, not `/usr/share`, because the interpreter is
  architecture-dependent.
- **No `PATH` changes.** `runner.py` passes ansible-runner the `ansible-playbook` next to the running interpreter
  (`binary=`), so the same code works in this virtualenv, in `bootstrap.sh`'s on the ISO and in development.
- **One PKGBUILD, at the root of this repo**, versioned with the code. `install` builds it from the source tree it
  runs from and installs it on the target with `pacman -U` ([#48](https://github.com/jcorgue/keystone/issues/48));
  the AUR receives a release copy of it ([#69](https://github.com/jcorgue/keystone/issues/69)).

## Consequences

- A `pacman -Syu`, including a new Python, can't break keystone: only a keystone release changes what it runs.
  What runs on a machine is what CI tested.
- Ansible modules still run on the target's `/usr/bin/python` (`ansible_python_interpreter` in `runner.py`): in the
  chroot during `install` there is no other, and modules only need the standard library. A future system Python
  newer than the pinned ansible-core supports as a target is the one remaining link to it; `apply`, which runs
  locally, could point modules at keystone's own interpreter instead.
- Security fixes in dependencies or the interpreter reach users only through keystone releases: keeping the lock
  current is part of releasing.
- The package is larger than a system-dependency one (an interpreter plus ansible and its collections), and
  architecture-specific (`arch=(x86_64)`) instead of `any`.
- Building needs network access (the interpreter and the wheels), which AUR packages may do and official ones
  don't. keystone can't enter the official repos without changing this decision.
- Not stripped and no debug package (`options=(!strip !debug)`): binaries from wheels and the standalone
  interpreter are shipped as built.
- `makepkg` writes `src/`, `pkg/` and the built package next to the PKGBUILD: they are ignored by git.
- Exporting `poetry.lock` for the build needs `poetry-plugin-export` in Poetry 2. The PKGBUILD runs both through
  `uv tool run` on the standalone interpreter, at the Poetry version CI uses (a unit test keeps them equal), so the
  only build dependency is `uv`. Arch's `python-poetry` would belong to the system Python: on an ISO older than a
  Python bump, `bootstrap.sh`'s partial upgrade (`pacman -Sy`, then `-S`) installs it for a Python the ISO doesn't
  have, and it fails to start.
