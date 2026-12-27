# ADR-0005: Secrets come from environment variables or a prompt

Date: 2026-12-05

Discussion: [#155](https://github.com/jcorgue/keystone/issues/155)

## Status

Accepted

## Context

The config repo may be public. User passwords can be stored as hashes, but `cryptsetup` and NetworkManager/iwd do
not accept a pre-hashed secret the way `/etc/shadow` does, so the LUKS and Wi-Fi passphrases are needed in
plaintext at runtime.

`install` needs both, once. `apply` runs again and again, and needs less: only the live ISO's roles use the LUKS
passphrase, and NetworkManager already keeps the Wi-Fi one on the system, in a profile per network that only root reads.
`sudo` also resets the environment by default, so an exported variable doesn't reach `sudo keystone apply`.

Whether a variable is set isn't part of the config: the same `system.yml` would be valid or not depending on the
terminal it is checked from.

Alternatives discarded:

- **Requiring the variables on every `apply`.** Changing the hostname would need the Wi-Fi passphrase.
- **Leaving a changed passphrase to NetworkManager alone.** The user would declare the network in keystone and then have
  to go elsewhere to keep it working.
- **Taking the Wi-Fi out of the config.** Coherent too, but the system wouldn't be online after the install.
- **Secrets encrypted in the repo** (age, SOPS, ansible-vault), for now. It is the only fully declarative way and the
  preferred one for later ([#51](https://github.com/jcorgue/keystone/issues/51)), but it needs a key to keep, back up
  and carry to the ISO for a reinstall: too much for a single passphrase.

## Decision

**Plaintext secrets are never stored in the repo.** The LUKS and Wi-Fi passphrases are read at runtime. User passwords
are stored in the config as SHA-512 crypt hashes (`$6$...`).

**The contract validates the config, not the environment.** Once the config is valid, and before changing anything,
each command gets the secrets it needs and fails if one is missing:

- **`install`** needs the LUKS passphrase, with encryption enabled, and the Wi-Fi one, with Wi-Fi enabled.
- **`apply`** never needs the LUKS passphrase, and needs the Wi-Fi one only to write the profile of the network.

**Both look for a secret in the same places, in this order:**

1. Its environment variable.
2. Only `apply`: the profile NetworkManager already has for the network, which is left as it is.
3. A prompt in the terminal that doesn't show what is typed. `install` asks for the LUKS passphrase twice when it is
   going to encrypt the disk: a typo would lock the user out of it.
4. Without a terminal to ask in, the command fails.

**The Wi-Fi passphrase is changed from keystone too**: `apply --ask-wifi-passphrase` skips the existing profile, so it
asks for the passphrase and writes the profile with it. The variable does the same for scripts. The passphrase isn't in the
config, so keystone can't tell that it changed: someone has to say so. For the same reason, `apply` keeps one changed in
NetworkManager instead of overwriting it with nothing to compare it to.

## Consequences

- No plaintext secret ever lands in the repo.
- A normal `apply` asks for nothing.
- Nobody has to write a passphrase in a command, where the shell's history keeps it.
- With the Wi-Fi down, `apply --ask-wifi-passphrase` works on a machine that follows a local config repo. One that
  follows a remote repo needs another connection, since `apply` gets the repo first (ADR-0008).
- Scripts pass the variable through `sudo` with `--preserve-env=<variable>`.
- A missing secret is reported after the errors of the config, not among them.
- Secrets must never reach the `ansible-playbook` command line (see
  [architecture.md](../development/architecture.md#secrets-and-ansible-runner)).
- Known gap: in a public repo, password hashes are exposed to offline cracking
  ([#51](https://github.com/jcorgue/keystone/issues/51)).
