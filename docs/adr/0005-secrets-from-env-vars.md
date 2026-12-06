# ADR-0005: Secrets come from environment variables

Date: 2026-12-05

## Status

Accepted

## Context

The config repo may be public. User passwords can be stored as hashes, but `cryptsetup` and NetworkManager/iwd do
not accept a pre-hashed secret the way `/etc/shadow` does, so the LUKS and Wi-Fi passphrases are needed in
plaintext at runtime.

## Decision

The LUKS passphrase and Wi-Fi passphrase are read from environment variables at runtime, never stored in the repo.
User passwords are stored as SHA-512 crypt hashes (`$6$...`).

## Consequences

- No plaintext secret ever lands in the repo.
- Secrets must never reach the `ansible-playbook` command line (see
  [architecture.md](../development/architecture.md#secrets-and-ansible-runner)).
- Known gap: in a public repo, password hashes are exposed to offline cracking. SOPS or ansible-vault will be
  added later.
