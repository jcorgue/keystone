#!/usr/bin/env bash
# SessionStart hook: tell Claude which issue and PR the branch belongs to, and which sandbox VMs are running.
#
# Claude Code adds the output to the session's context. It already includes the branch and the uncommitted changes on
# its own, so they are left out here. A failed lookup is reported as such and never stops the session.

set -uo pipefail

GH_TIMEOUT=5  # seconds, for each request: the first prompt waits for this hook

cd "${CLAUDE_PROJECT_DIR}" || exit 0

branch="$(git branch --show-current)"

# Branches are named after their issue (fix/96-duplicate-lv-names), except the ones of a phase and main
if [[ "${branch}" =~ ^[a-z]+/([0-9]+)- ]]; then
  number="${BASH_REMATCH[1]}"
  issue="$(timeout "${GH_TIMEOUT}" gh issue view "${number}" --json title,state,milestone \
    --jq '"\(.title) [\(.state), milestone: \(.milestone.title // "none")]"' 2>/dev/null)" \
    || issue="(couldn't be read from GitHub)"
  echo "Issue of this branch: #${number} ${issue}"
fi

if [[ -n "${branch}" && "${branch}" != main ]]; then
  pr="$(timeout "${GH_TIMEOUT}" gh pr list --head "${branch}" --state all --limit 1 --json number,title,state,isDraft \
    --jq '.[] | "#\(.number) \(.title) [\(if .isDraft then "DRAFT" else .state end)]"' 2>/dev/null)" \
    || pr="(couldn't be read from GitHub)"
  echo "PR of this branch: ${pr:-none yet}"
fi

# One directory per VM: .test_environment for sandbox.sh by hand, and one below it for each VM of an integration run.
# VMs whose SANDBOX_DIR or KEYSTONE_IT_DIR is somewhere else aren't found.
mapfile -t pid_files < <(find .test_environment -name qemu.pid 2>/dev/null)
for pid_file in "${pid_files[@]}"; do
  # A stale pid file (e.g. after kill -9) points to no process
  if kill -0 "$(<"${pid_file}")" 2>/dev/null; then
    echo "Sandbox VM running: SANDBOX_DIR=$(dirname "${pid_file}")"
  fi
done

exit 0
