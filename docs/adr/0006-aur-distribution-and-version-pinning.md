# ADR-0006: Distribution: AUR package; the repo declares the keystone it needs

Date: 2026-12-05

## Status

Accepted

## Context

The Ansible roles ship inside the Python package, so a config repo only works with the keystone versions that
have the features it uses and read its schema. keystone must also be present on the installed system for `apply` to run.

## Decision

keystone is distributed as an AUR package and installed on the target during `install`. `keystone.yml` declares
the minimum keystone version the repo needs, plus the `schema_version` it is written in. keystone refuses to apply a
repo whose requirements it does not satisfy. How both change between releases is ADR-0016.

## Consequences

- A keystone too old for a repo refuses it instead of applying it wrong.
- Until the AUR package exists, `bootstrap.sh` installs keystone into a venv on the ISO, as it does today.
