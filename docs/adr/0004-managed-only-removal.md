# ADR-0004: Removal semantics: managed resources only

Date: 2026-12-05 (clarified 2026-12-20: the state file, ADR-0011)

## Status

Accepted

## Context

A declarative system must remove things that disappear from the config. But on first adoption the machine already
has packages, services and files keystone never declared, and users still run `pacman -S` by hand.

## Decision

When something disappears from `system.yml`, keystone removes it **only if keystone installed it** in a previous
generation. The state file (ADR-0011) records managed packages, services and files per generation; removal is
`previous_managed - current_declared`.

## Consequences

- Safe on first adoption and coexists with manual `pacman -S`.
- A strict mode ("only what is declared may be installed", à la decman/aconfmgr) is riskier and deferred.
- Later: a drift warning for explicitly installed packages not in the config, and an opt-in strict mode.
