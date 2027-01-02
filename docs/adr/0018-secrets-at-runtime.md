# ADR-0018: Secrets reach Ansible in an encrypted file under `/run`

Date: 2027-01-02

Discussion: [#72](https://github.com/jcorgue/keystone/issues/72)

## Status

Accepted

## Context

keystone decrypts the secrets of the config (ADR-0005) and Ansible uses them. ansible-runner records what it is given,
the command line and the environment included, so neither can carry a secret.

On the ISO only root is logged in, and everything is gone after a reboot. `apply` runs on a system that stays on and may
have more users:

- Anyone can create files in `/tmp`. ansible-runner reads variables and settings from its working directory, so another
  user who created it first could run commands as root in the next `apply`.
- A process killed with `SIGKILL` can't delete its files.

Alternatives discarded:

- **A random directory for each run.** Nobody could create it first, but ansible-runner only prunes old runs inside the
  same directory, so they would pile up.
- **A pipe or an in-memory file (`memfd`) instead of a file.** Ansible reads the secrets several times, from several
  processes: a pipe can be read only once, and a `memfd` would have to be inherited by all of them.
- **A plaintext file, only protected by its permissions.** Only root could read it, and root can already read the
  key. But a mistake in the permissions, or the memory going to an unencrypted swap, would expose the secrets.

## Decision

**What a run needs on disk is in a directory only its user can enter:**

| Command | Directory | Owner |
|---------|-----------|-------|
| `install`, `apply` | `/run/keystone` | root, `0700` |
| `apply-user` | `/run/user/<uid>/keystone` | The user, `0700` |

- It holds ansible-runner's working directory and the secrets file. Both parents are in memory, and no other user can
  create anything in them.
- A run deletes the secrets file when it ends, and the one that a killed run left behind when it starts.

**The secrets file is encrypted with `ansible-vault`**, with a random password for each run. keystone gives it to
Ansible through the prompt of `--ask-vault-pass`, so it is never in a file, an argument or the environment. Ansible
decrypts the file when a task reads it, and the tasks don't change.

**Every task that uses a secret sets `no_log: true`**, and a test checks it.

## Consequences

- What a killed run leaves can't be opened: its password was only in memory.
- Nothing is left after a reboot, the records of ansible-runner included.
- ansible-runner answers the prompt by its text. ansible-core is pinned, so that text can only change when keystone
  updates it: the integration tests would fail.
- This doesn't protect the secrets from root, or from the user in the case of `apply-user`: they can read the key
  itself.
