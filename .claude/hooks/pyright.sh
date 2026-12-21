#!/usr/bin/env bash
# PostToolUse hook: type check the project after Claude edits a Python file of the package or the tests.
#
# Reads the hook payload (JSON) from stdin. The whole project is checked, as in pre-commit: a change in one file
# can break the types of another. Errors are reported back to Claude (exit 2), so they get fixed in the same turn.

set -uo pipefail

file_path="$(jq -r '.tool_input.file_path // empty')"

[[ "${file_path}" == *.py && -f "${file_path}" ]] || exit 0
[[ "${file_path}" == "${CLAUDE_PROJECT_DIR}"/keystone/* || "${file_path}" == "${CLAUDE_PROJECT_DIR}"/tests/* ]] \
  || exit 0

check_output="$(poetry -C "${CLAUDE_PROJECT_DIR}" run pyright -p "${CLAUDE_PROJECT_DIR}" 2>&1)"
check_rc=$?

if [[ "${check_rc}" -ne 0 ]]; then
  echo "pyright found type errors after editing ${file_path}:" >&2
  echo "${check_output}" | tail -n 60 >&2
  exit 2
fi
