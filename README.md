# repo-baseline

Shared CI and GitHub settings for my actively maintained repositories (the ones
that use [renovate-config](https://github.com/AndreaCovelli/renovate-config)).

## Shared check action

`.github/actions/check` checks out the repository, skips the work when no
relevant path changed, installs the tools locked in `mise.toml`, and runs
`mise run check`. Use it as a step of one job named `Validate`, the only check
the `main` ruleset requires. Hosted runners bill every job by the started
minute, so one job instead of a check job plus a gate job halves the cost of a
typical run.

### Migrating to v2

Call `tree-validated` once and pass its output to each `check` as `validated`.
This replaces automatic reuse and the `reuse` input. Move `check-name` to
`tree-validated` and grant its job `actions: read` instead of `checks: read`.
Use the PR step name below in the required job to record what checkout tested.
Without this evidence a push runs the checks again.

List all tools a task needs in `install-args` or leave it empty to install
everything. The action disables implicit tool installs during tasks.
Use `setup-task` for prerequisites on normal runs and `seed-task` for warming a
missing dependency cache on an already validated push. Set both to the same
task if it serves both purposes.

```yaml
permissions:
  contents: read

concurrency:
  group: ci-${{ github.workflow }}-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}

jobs:
  validate:
    name: Validate
    runs-on: ubuntu-26.04
    timeout-minutes: 10
    permissions:
      actions: read
      contents: read
      pull-requests: read
    steps:
      - name: Look for an earlier validation
        id: earlier
        uses: AndreaCovelli/repo-baseline/.github/actions/tree-validated@<sha> # vX.Y.Z
      - name: >-
          ${{ github.event_name == 'pull_request' &&
              format('Validate PR #{0} at {1}', github.event.number, github.sha) || 'Check' }}
        id: check
        uses: AndreaCovelli/repo-baseline/.github/actions/check@<sha> # vX.Y.Z
        with:
          validated: ${{ steps.earlier.outputs.validated }}
          paths: |
            **/*.go
            go.mod
            go.sum
            mise.toml
            mise.lock
            .github/workflows/**
      # Later repository-specific steps:
      # if: steps.check.outputs.relevant == 'true'
```

| Input | Default | Purpose |
|---|---|---|
| `paths` | empty (always run) | One paths-filter pattern per line. A list of only `!pattern` exclusions includes all other files. |
| `force` | `false` | run regardless of changed paths and earlier results (release workflows) |
| `validated` | `false` | result from `tree-validated`, honored only on ordinary default-branch pushes |
| `task` | `check` | mise task to run |
| `setup-task` | empty | mise task to run before normal checks |
| `seed-task` | empty | mise task used only to populate a missing cache on a reused push |
| `install-args` | empty (all tools) | subset of mise tools to install |
| `cache-path` | empty (no cache) | dependency cache directories, one per line |
| `cache-key-files` | empty | File globs for the dependency cache key. If none match, the action warns and skips dependency caching. |
| `checkout` | `true` | `false` when an earlier step already checked out |

Outputs: `relevant` is `true` when the task ran; `reused` is `true` when a push
skipped it because a pull request already validated the tree. Gate later steps
on `relevant`.

Set `timeout-minutes` on the job from its normal runtime plus headroom: a stalled
tool download otherwise bills until the timeout.

A default-branch push is compared with the last commit whose push run of this
workflow passed, not with the previous commit, so an unrelated push cannot turn
a failed branch green. This needs `actions: read`; without it, or when no
earlier commit passed, every check runs.
Pull requests with more than 3,000 changed files, or an unknown count, always
run the checks.

Never put `paths:` on the caller's `pull_request` trigger: a required check that
never reports blocks the pull request.

### Selecting checks yourself

A workflow that chooses its jobs without `paths` needs the same comparison. After a
checkout with `fetch-depth: 0`, call `last-green` in a job with `actions: read` and
compare the push with its `sha` output. When `sha` is empty, run every check. Reuse a
`tree-validated` result only when `sha` equals `github.event.before`, because the pull
request selected checks for its own changes alone.

### Skipping work a pull request already did

On a default-branch push, `tree-validated` finds the merged PR and looks up
this workflow's latest pull request run for its head SHA. Both that run and
its required job (`check-name`, default `Validate`) must have succeeded. The
successful step named `Validate PR #<number> at <github.sha>` identifies the
synthetic merge commit tested by the default checkout. Use this convention
only when the workflow really tests that commit. The tree must match the
push and the parents must match the previous branch tip and PR head.
Missing evidence, a force push or an API error means the checks run. So does a
previous branch tip that has not passed when `paths` is set, because the pull
request's path filter covered only its own changes.

A reused push sets up the tools, so the default branch saves a tools cache
for a changed `mise.lock` or one GitHub evicted. Other `mise.toml` edits keep
the tools cache. With a `seed-task`, it also
looks up the exact dependency key; on a miss it restores any fallback and
seeds the new key.
Only pushes to the default branch save caches. PRs can read the base
branch's caches, but cannot populate that branch's cache scope.

## Settings and rulesets

`baseline/` describes the repository settings, Actions token permissions, the
requirement to pin actions by full commit SHA, security features, and rulesets
every managed repository should have. The CLI discovers the owner's repositories
whose `renovate.json` extends `github>AndreaCovelli/renovate-config`, skipping
forks and archived repositories.
The root `renovate.json` takes precedence over `.github/renovate.json`. Both
support JSON comments. A parse error stops discovery and identifies the
repository and file. The baseline CLI requires Python 3, jq and gh.

```sh
bin/baseline check                    # drift report for every managed repository
bin/baseline check my-repo            # one repository
bin/baseline apply --only settings,security my-repo
bin/baseline apply my-repo            # everything, including rulesets
```

Before making `Validate` mandatory, `apply` looks for a completed GitHub Actions
check with that name on the latest default branch commit. If any selected
repository lacks the required result, the batch stops before writing changes.
Enable CI there and wait for the check to finish before retrying.

`check` never changes anything. `apply` needs explicit repository names or
`--all`. Rulesets that the baseline does not manage are reported, never deleted.
