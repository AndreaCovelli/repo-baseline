#!/usr/bin/env bash
# Print the newest ancestor whose push run of this workflow passed. Comparing
# with the previous commit instead would let an unrelated push turn a failed
# branch green without rerunning the checks.
set -euo pipefail

result() {
  echo "sha=$1" | tee -a "${GITHUB_OUTPUT:-/dev/null}"
  echo "$2" >&2
  exit 0
}

workflow=${GITHUB_WORKFLOW_REF%@*}
workflow=${workflow##*/}

# An empty result makes the caller run every check.
runs=$(gh api -X GET "repos/${GITHUB_REPOSITORY:?}/actions/workflows/$workflow/runs" \
  -f branch="${GITHUB_REF_NAME:?}" -f event=push -f status=success -F per_page=50) ||
  result "" "Cannot list workflow runs (needs actions: read); running every check"

# Skip this commit's own runs, so a manual rerun does not compare it with itself.
commits=$(jq -r --arg sha "${GITHUB_SHA:?}" \
  '.workflow_runs[].head_sha | select(. != $sha)' <<<"$runs")
for commit in $commits; do
  if git merge-base --is-ancestor "$commit" "$GITHUB_SHA" 2>/dev/null; then
    result "$commit" "Comparing with $commit, the last commit that passed"
  fi
done
result "" "No earlier commit passed; running every check"
