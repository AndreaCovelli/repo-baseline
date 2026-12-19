#!/usr/bin/env bash
# The Actions API reports the PR head, but checkout tests the synthetic merge.
# The caller records that merge SHA in a step of the required job.
set -euo pipefail

result() {
  echo "validated=$1" | tee -a "${GITHUB_OUTPUT:-/dev/null}"
  echo "$2" >&2
  exit 0
}

repo="repos/${GITHUB_REPOSITORY:?}"
sha="${GITHUB_SHA:?}"
workflow=${GITHUB_WORKFLOW_REF%@*}
workflow=${workflow##*/}
[[ -n "$workflow" && -n "${BEFORE:-}" ]] || result false "No workflow or base for comparison"

pulls=$(gh api "$repo/commits/$sha/pulls") || result false "Cannot list associated PRs"
pr=$(jq -er --arg sha "$sha" --arg branch "$GITHUB_REF_NAME" '
  first(.[] | select(.merged_at and .merge_commit_sha == $sha and .base.ref == $branch)
    | [.number, .head.sha] | @tsv)' <<<"$pulls") || result false "No matching merged PR"
read -r number head <<<"$pr"

# Limit the search to this workflow and the latest run for this head. A different
# PR, a rerun in progress, or an older workflow without a marker all mean recheck.
runs=$(gh api "$repo/actions/workflows/$workflow/runs?event=pull_request&head_sha=$head") ||
  result false "Cannot read PR workflow runs"
run=$(jq -er '(.workflow_runs | max_by(.run_number)) |
  select(.status == "completed" and .conclusion == "success") |
  "\(.id)/attempts/\(.run_attempt)"' <<<"$runs") || result false "No successful PR run"

jobs=$(gh api "$repo/actions/runs/$run/jobs?per_page=100") || result false "Cannot read PR jobs"
merge=$(jq -er --arg job "${CHECK_NAME:-Validate}" --arg prefix "Validate PR #$number at " '
  first(.jobs[] | select(.name == $job and .conclusion == "success") |
    .steps[] | select(.conclusion == "success" and (.name | startswith($prefix))) |
    .name | ltrimstr($prefix) | select(test("^[0-9a-f]{40}$")))' <<<"$jobs") ||
  result false "No evidence of the tested PR merge"

tested=$(gh api "$repo/git/commits/$merge") || result false "Cannot read tested merge"
pushed=$(gh api "$repo/git/commits/$sha") || result false "Cannot read pushed commit"
# Require the same base as well as the same tree. Otherwise the PR's path
# filters may have covered only part of a multi-commit push.
jq -e --arg before "$BEFORE" --arg head "$head" --argjson push "$pushed" '
  [.parents[].sha] == [$before, $head] and .tree.sha != null and .tree.sha == $push.tree.sha
' <<<"$tested" >/dev/null || result false "PR base, head or tested tree differs"

result true "PR #$number passed on the same tree and base"
