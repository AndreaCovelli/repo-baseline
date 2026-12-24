#!/usr/bin/env bash
# Decide whether a task has to run for the checked-out commit. Skipping needs
# proof: whenever some is missing, the task runs.
set -euo pipefail
# Git Bash on Windows would rewrite the pathspecs as Windows paths.
export MSYS_NO_PATHCONV=1

repo=${GITHUB_REPOSITORY:?}
workflow=${GITHUB_WORKFLOW_REF%%@*}
workflow=${workflow#"$repo"/}

default_branch_push=false
if [[ "$GITHUB_EVENT_NAME" == push && "$GITHUB_REF" == "refs/heads/$DEFAULT_BRANCH" ]]; then
  default_branch_push=true
fi

# Name the evidence after the content the task sees, not after a commit: a
# squash merge gets a new commit with the tree the pull request tested. The hash
# tells apart keys and tasks that look the same once joined and sanitized.
evidence=""
if tree=$(git rev-parse 'HEAD^{tree}' 2>/dev/null); then
  key=${EVIDENCE_KEY:-$GITHUB_JOB}
  id=$(printf '%s\0' "$key" "$TASK" | git hash-object --stdin)
  evidence="validated-$key-$TASK-${id:0:12}-$tree"
  evidence=${evidence//[^A-Za-z0-9._-]/-}
else
  error=$(git rev-parse 'HEAD^{tree}' 2>&1 >/dev/null) || true
  error=${error//'%'/%25}
  echo "::warning::$TASK: cannot skip or record a pass, git cannot read the checkout: ${error//$'\n'/%0A}"
fi

# result RELEVANT REUSED REASON
result() {
  {
    echo "relevant=$1"
    echo "reused=$2"
    echo "evidence=$evidence"
    echo "default-branch-push=$default_branch_push"
  } | tee -a "${GITHUB_OUTPUT:-/dev/null}"
  echo "::notice::$TASK: $3"
  exit 0
}

# Print the newest ancestor whose push run of this workflow passed. Comparing
# with the previous commit instead would let an unrelated push turn a failed
# branch green without rerunning the checks.
last_green() {
  local commits commit
  commits=$(gh api -X GET "repos/$repo/actions/workflows/${workflow##*/}/runs" \
    -f branch="$GITHUB_REF_NAME" -f event=push -f status=success -F per_page=50 \
    --jq '.workflow_runs[].head_sha') || return 1
  for commit in $commits; do
    # Skip this commit's own runs, so a rerun does not compare it with itself.
    if [[ "$commit" != "$GITHUB_SHA" ]] &&
      git merge-base --is-ancestor "$commit" "$GITHUB_SHA" 2>/dev/null; then
      echo "$commit"
      return
    fi
  done
  return 1
}

# Print the commit whose checks already cover everything unchanged since.
base_commit() {
  case "$GITHUB_EVENT_NAME" in
    pull_request)
      # Only the merge commit GitHub creates has the base as its first parent.
      [[ "$(git rev-parse HEAD)" == "$GITHUB_SHA" ]] || return 1
      git rev-parse --quiet --verify 'HEAD^2' >/dev/null || return 1
      git rev-parse 'HEAD^1'
      ;;
    push)
      [[ "$FORCED" != true ]] || return 1
      if [[ "$default_branch_push" == true ]]; then
        last_green
      else
        git rev-parse --quiet --verify "$BEFORE^{commit}"
      fi
      ;;
    *) return 1 ;;
  esac
}

# Succeed if a pull request run of this workflow recorded the evidence and
# passed. A fork can upload any artifact, so its runs do not count.
passed_in_pull_request() {
  local runs run details
  runs=$(gh api -X GET "repos/$repo/actions/artifacts" -f name="$evidence" -F per_page=100 \
    --jq '.artifacts[].workflow_run
      | select(.id != null and .head_repository_id == .repository_id) | .id') || return 1
  for run in $runs; do
    details=$(gh api "repos/$repo/actions/runs/$run" \
      --jq '[.event, .conclusion, .path] | join(" ")') || continue
    [[ "${details%%@*}" != "pull_request success $workflow" ]] || return 0
  done
  return 1
}

pathspecs=()
while IFS= read -r pattern; do
  pattern="${pattern#"${pattern%%[![:space:]]*}"}"
  pattern="${pattern%"${pattern##*[![:space:]]}"}"
  [[ -n "$pattern" && "$pattern" != \#* ]] || continue
  # Git would match these literally, or ** within one directory only, find no
  # change and skip the task.
  if [[ "$pattern" == *['{|']* || "$pattern" =~ [!@+?*]\( ||
    "${pattern#!}" =~ [^/]\*\*|\*\*[^/] ]]; then
    echo "::error::Unsupported path pattern '$pattern': git globs have no braces, extglobs or |, and ** must be a whole path segment"
    exit 1
  fi
  if [[ "$pattern" == '!'* ]]; then
    pathspecs+=(":(exclude,glob)${pattern#!}")
  else
    pathspecs+=(":(glob)$pattern")
  fi
done <<<"$PATTERNS"

[[ "$FORCE" != true ]] || result true false "running because force is set"
[[ -n "$evidence" ]] || result true false "running, git cannot read the checkout"

reason=running
if ((${#pathspecs[@]})); then
  # Git cannot match patterns inside a submodule, so any submodule change counts.
  submodule=$'\n:([0-7]+ )?160000 '
  if ! base=$(base_commit); then
    echo "No commit to compare with"
  elif ! changes=$(git diff --raw --no-renames --ignore-submodules=none "$base" HEAD); then
    echo "Cannot list the changes since $base"
  elif [[ $'\n'"$changes" =~ $submodule ]]; then
    reason="running, a submodule changed"
  elif git diff --quiet "$base" HEAD -- "${pathspecs[@]}"; then
    result false false "skipped, no relevant change since $base"
  fi
fi

if [[ "$default_branch_push" == true ]] && passed_in_pull_request; then
  result false true "skipped, a pull request passed on the same files"
fi

result true false "$reason"
