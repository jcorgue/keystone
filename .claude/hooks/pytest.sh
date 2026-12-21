#!/usr/bin/env bash
# PostToolUse hook: run the unit tests after Claude edits a Python file of the package or the tests.
#
# Reads the hook payload (JSON) from stdin. Failures are reported back to Claude (exit 2), so they get fixed in
# the same turn. Coverage is skipped here: mid-change dips are expected, and the threshold is enforced by
# pre-commit and CI instead.

set -uo pipefail

file_path="$(jq -r '.tool_input.file_path // empty')"

[[ "${file_path}" == *.py && -f "${file_path}" ]] || exit 0
[[ "${file_path}" == "${CLAUDE_PROJECT_DIR}"/keystone/* || "${file_path}" == "${CLAUDE_PROJECT_DIR}"/tests/* ]] \
  || exit 0

test_output="$(poetry -C "${CLAUDE_PROJECT_DIR}" run pytest --no-cov -q --tb=short -p no:cacheprovider \
  "${CLAUDE_PROJECT_DIR}/tests/unit" 2>&1)"
test_rc=$?

if [[ "${test_rc}" -ne 0 ]]; then
  echo "pytest failed after editing ${file_path}:" >&2
  echo "${test_output}" | tail -n 60 >&2
  exit 2
fi
