# ADR-0006: Distribution: AUR package; the repo pins the keystone version

Date: 2026-12-05

## Status

Accepted

## Context

The Ansible roles ship inside the Python package, so a config repo only works with the keystone versions whose
roles and schema it was written for. keystone must also be present on the installed system for `apply` to run.

## Decision

keystone is distributed as an AUR package and installed on the target during `install`. `keystone.yml` declares
the keystone version the repo targets, plus a `schema_version`. keystone refuses to apply a repo whose
requirements it does not satisfy.

## Consequences

- Config and keystone version are pinned together, the role a `flake.lock` plays in NixOS.
- Until the AUR package exists, `bootstrap.sh` installs keystone into a venv on the ISO, as it does today.
