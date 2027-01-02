# ADR-0005: Secrets are encrypted in the config repo

Date: 2026-12-05

Discussion: [#155](https://github.com/jcorgue/keystone/issues/155)

## Status

Accepted

## Context

A config needs secrets: the LUKS passphrase, the Wi-Fi one, the passwords of the accounts. The repo may be public, so
it can't hold them in plaintext. A password hash is exposed there too, to offline cracking.

`install` needs them once. `apply` runs again and again, and shouldn't have to ask for anything.

[age](https://age-encryption.org) encrypts to a public key, and only the private one decrypts. The same value can be
encrypted to several keys, and any of them opens it. It can also encrypt with a password.

Alternatives discarded:

- **Environment variables or a prompt.** Every command would depend on the terminal it runs from, `sudo` drops the
  variables, and nothing says which Wi-Fi passphrase a machine should have.
- **SOPS or ansible-vault.** SOPS is one more program to install, and it signs the whole file: editing any other value
  by hand breaks it. ansible-vault only works with a password.
- **Encrypting each secret with a password.** `apply` would have to ask for it or store it, and opening each secret
  takes about a second.
- **The private key in a file the user keeps.** Nobody could attack it from the repo, but the file has to be carried
  from the machine where the repo is created to the ISO, and to every reinstall, and losing it loses the secrets.
- **A master password chosen by the user.** In a public repo anybody can try passwords without limit, and a weak one
  would fall.
- **The private key only on the machines**, as nami and the NixOS tools (agenix, sops-nix) do. The repo would hold
  nothing protected by a password, but a new install would need a copy of the key, or another machine that can already
  open the secrets. chezmoi documents the same approach as keystone.
- **One key per machine.** A stolen machine would only expose its own secrets, but adding one means encrypting the
  shared secrets again from another that can already open them.
- **One key for the system and the home.** `apply-user` runs without root (ADR-0013), so the user would need a copy of
  it, and any program they run could read the LUKS passphrase and the password hashes.
- **YAML anchors to refer to a secret.** They don't work across files, so the secrets couldn't be in a file of their
  own.
- **Rewriting the YAML files with `ruamel.yaml`.** It keeps most comments, but writes the whole file again: it changes
  lines nobody touched and, in a bracketed list of several lines, loses the comments.

## Decision

**Every secret is in the config repo, encrypted with age, and nowhere else.** keystone reads none from the environment.
To open them, the only thing it may ask for is the master password.

```yaml
# hosts/common/secrets.yml, or any other file of the config
secrets:
  wifi_home: |
    -----BEGIN AGE ENCRYPTED FILE-----
    ...

# hosts/laptop/config.yml
network:
  wifi:
    passphrase: !secret wifi_home
```

- `secrets` is a section like any other (ADR-0002): it can be imported or shared in `hosts/common`, and the host's
  value wins.
- A field that holds a secret only accepts a reference to one, and `secrets` only accepts encrypted values. Plaintext
  is an error that doesn't repeat the value.
- Password hashes are secrets too. What is encrypted is the hash, which is what `/etc/shadow` holds: with a plaintext
  password, each `apply` would compute a different hash and report a change.
- A reference to a missing secret is an error only if it is used. In something turned off (`wifi.enabled: false`) it
  is ignored.
- The secrets of the user scope (ADR-0013) go in `home.secrets`, and only the `home` section refers to them. The rest of
  the config refers to `secrets`.

**Each repo has two key pairs, in `keystone-key.yml`**, next to `keystone.yml`: `system` for `secrets`, and `home` for
`home.secrets`.

```yaml
system:
  public_key: age1...
  private_key: |
    -----BEGIN AGE ENCRYPTED FILE-----
    ...
home:
  public_key: age1...
  private_key: |
    -----BEGIN AGE ENCRYPTED FILE-----
    ...
```

- The public keys encrypt, so storing a secret asks for nothing. The private ones decrypt, and are themselves encrypted
  with the **master password**, the same for both.
- keystone generates the master password and shows it once. The user can't choose it, and keystone doesn't store it.
- It is ten random words from the [EFF's long list](https://www.eff.org/dice), about 129 bits: as strong as age itself,
  so the key is no easier to attack than the secrets. They are separated by spaces, which every keyboard layout has in
  the same place.
- Both pairs are created together, with the first secret of a repo that has none, whether `init` or `keystone secret
  set` stores it. Adding the second one later would mean asking for the master password. No command creates them on its
  own, and a repo without secrets has none.
- It is a file of its own because keystone writes it, while `keystone.yml` is the user's. It doesn't end in `.key`,
  which many `.gitignore` files exclude.

**Each machine keeps the private keys open.** The paths are fixed:

| Key | Path | Who can read it |
|-----|------|-----------------|
| `system` | `/var/lib/keystone/secrets.key` | Only root |
| `home` | `~/.local/share/keystone/home.key` | Only the user |

- `install` asks for the master password, or reads it from the file given with `--password-file`, and stores the keys it
  opens. Without the right password it stops before touching the disk.
- `apply` and `apply-user` use those copies and ask for nothing. If the one they need is missing or isn't the key of the
  repo, they ask for the master password once and store it again. Without a terminal they fail and say so.

**Each command checks what it can:**

| | References and format | Opens the secrets and checks their contents |
|---|---|---|
| `validate --schema-only` | Yes | No |
| `validate` | Yes | Those whose key it can read. For the rest it warns, once |
| `install`, `apply`, `apply-user` | Yes | Always, before changing anything, and only the secrets they use |

**`keystone secret` manages them:**

| Command | What it does | Needs the private key |
|---------|--------------|-----------------------|
| `set <name> [--hash]` | Creates or changes a secret. `--hash` stores the hash of a password | No |
| `remove <name>` | Removes it. Refuses if something turned on uses it, in any host, unless `--force` is given | No |
| `list` | Shows the names and the fields that use each one | No |
| `show <name>` | Shows a value | Yes: the machine's copy, or the master password |

- They need a config repo: without `keystone.yml` they fail and point to `keystone init --manifest-only`.
- A value is never an argument, where the shell's history keeps it: it is asked for without showing it, or read from
  standard input, which also takes values of several lines.
- `set` and `remove` change only the text of the secret, and leave the rest of the file as the user wrote it. Before
  writing, keystone reads the result back and checks that it is the previous config plus the change. If it can't edit
  the file safely (an alias, a merge), it writes nothing and shows what to paste.
- A new secret goes to the file of the host, or of `common`, that already has `secrets`. With none or several, to its
  `config.yml`, or to the one given with `--file`.

## Consequences

- `apply` normally asks for nothing, and a repo can be public without exposing a password hash.
- Every repo needs its keys, since every config has a user's password.
- A reinstall or another machine needs only the repo and the master password.
- The secrets of a public repo are as safe as the master password. Changing it doesn't protect the copies of the
  keys already in the history of git.
- Forgetting the master password loses no secret while a machine keeps the keys, but a new install needs the repo's keys
  replaced from that machine ([#201](https://github.com/jcorgue/keystone/issues/201)). Without one, new keys are created
  and the secrets are set again.
- On a machine without disk encryption, whoever takes the disk gets the keys.
- A program the user runs can read the secrets of the home, but not those of the system.
- With more users ([#127](https://github.com/jcorgue/keystone/issues/127)), a single `home` key would let each one read
  the secrets of the others: each would need their own.
- Whoever gets the key of one machine reads the secrets of all of them, also the old ones in the history of git.
  Replacing the key means encrypting everything again, and changing the secrets themselves.
- age doesn't say which key a value is encrypted for: without the private key, `validate` can't tell that it is the
  wrong one.
- The CI of a user's repo can't check the contents of the secrets: giving it the master password would give it all of
  them.
- The LUKS passphrase is only used by `install`: changing it in the repo doesn't change the one of the disk.
- The repo of a private config is not reached with these secrets: a key inside the repo can't open the way to it.
- Secrets must never reach the `ansible-playbook` command line (see
  [architecture.md](../development/architecture.md#secrets-and-ansible-runner)).
