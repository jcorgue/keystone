#!/usr/bin/env bash
# PostToolUse hook: lint and format a Python file after Claude edits it.
#
# Reads the hook payload (JSON) from stdin, runs `ruff check --fix` and `ruff format` on the edited
# file when it is a .py file. Lint errors ruff cannot fix are reported back to Claude (exit 2), so
# they get fixed in the same turn instead of being discovered later.

set -uo pipefail

file_path="$(python3 -c 'import json, sys; i = json.load(sys.stdin).get("tool_input", {}); print(i.get("file_path", ""))')"

[[ "${file_path}" == *.py && -f "${file_path}" ]] || exit 0

ruff() {
  poetry -C "${CLAUDE_PROJECT_DIR}" run ruff "$@"
}

check_output="$(ruff check --fix --quiet "${file_path}" 2>&1)"
check_rc=$?

ruff format --quiet "${file_path}"

if [[ "${check_rc}" -ne 0 ]]; then
  echo "ruff found issues it could not fix in ${file_path}:" >&2
  echo "${check_output}" >&2
  exit 2
fi
