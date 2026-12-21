---
paths:
  - "**/*.sh"
---

# Shell rules

The shell scripts (`bootstrap.sh`, `sandbox.sh`, `.claude/hooks/`) are bash. Code must pass `shellcheck`. Disable a
check only on the line that needs it, with a comment saying why.

## Style

- Two-space indentation (`.editorconfig`), lines of at most 120 columns. A long command is split with `\`, each
  continuation indented two more spaces; a pipeline or `||` that doesn't fit starts the next line.
- `#!/usr/bin/env bash`, then a comment saying what the script does, then `set -uo pipefail`. Add `-e` unless the
  script checks every command itself, as `bootstrap.sh` does with `ex` to roll back.
- Constants and configuration at the top, in `UPPER_CASE`. Variables inside functions are declared `local`, in
  `lower_case`.
- Every variable expansion is quoted and braced: `"${name}"`, `"${array[@]}"`; positional and special parameters
  (`"$1"`, `"$@"`, `$?`) are only quoted. Tests use `[[ ]]`, never `[ ]` or `test`, except in a command that runs
  under another shell (e.g. over SSH).
- A function says what it does in a comment on its first lines. A script with functions ends with `main "$@"`; a
  short linear one (the hooks) runs from the top.
- A command's output goes into an array with `mapfile -t name < <(command)`, never by word-splitting `$(command)`.

## Messages and exit codes

- Every message starts with its level: `info:`, `warning:`, or the script's error prefix (`fatal:` in
  `bootstrap.sh`, `error:` in `sandbox.sh`). Errors and warnings go to stderr.
- A message longer than one line continues indented by four spaces inside the string, a command to copy by eight.
- Multi-line output (help, a success message) is a heredoc.
- A script with several failure causes gives each its own named exit code (`ERR_NO_NETWORK=2`), as `bootstrap.sh`
  does.
