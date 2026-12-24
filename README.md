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

### Migrating to v3

- Remove the `tree-validated` step, the `validated` input and the
  `Validate PR #… at …` step name. `check` now records and finds earlier passes
  itself, separately for each job and task.
- Drop `pull-requests: read`. Keep `actions: read`.
- With `checkout: "false"`, fetch two commits on pull requests and the full
  history on pushes. With less, `check` cannot compare and runs every time.
- `paths` takes git glob patterns. Braces, extglobs, `|` and a `**` that is not a
  whole path segment fail the step, for example `*.{js,ts}`, `!(docs)`,
  `(src|lib)/**` and `**.go`. Write `**/*.go` instead of `**.go`.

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
    steps:
      - name: Check
        id: check
        uses: AndreaCovelli/repo-baseline/.github/actions/check@<sha> # vX.Y.Z
        with:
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
| `paths` | empty (always run) | One git glob pattern per line. A list of only `!pattern` exclusions includes all other files. |
| `force` | `false` | run regardless of changed paths and earlier results (release workflows) |
| `task` | `check` | mise task to run |
| `evidence-key` | the current job id | Identifies the check whose passes can be reused. Use the same value in `check` and `decide`. |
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

A pull request is compared with its base. A default-branch push is compared with
the last commit whose push run of this workflow passed, not with the previous
commit, so an unrelated push cannot turn a failed branch green. This needs
`actions: read`; without it, after a force push, or when no earlier commit
passed, every check runs. A submodule update always runs the check, because git
can't match patterns inside a submodule.

Never put `paths:` on the caller's `pull_request` trigger: a required check that
never reports blocks the pull request.

### Skipping work a pull request already did

When the task passes on a pull request, `check` uploads a small artifact named
after the `evidence-key`, the task and the git tree it ran on. A default-branch
push whose tree has that artifact skips the task if the whole pull request run
succeeded. Artifacts from forks do not count. A missing or expired artifact, an
API error or a checkout git cannot read means the checks run.

Set `evidence-key` when calls share a job id and task but can run separately,
such as matrix legs or a reusable workflow called twice. Otherwise the pass of
one skips the other.

A reused push sets up the tools, so the default branch saves a tools cache
for a changed `mise.lock` or one GitHub evicted. Other `mise.toml` edits keep
the tools cache. With a `seed-task`, it also
looks up the exact dependency key; on a miss it restores any fallback and
seeds the new key.
Only pushes to the default branch save caches. PRs can read the base
branch's caches, but cannot populate that branch's cache scope.

### Skipping whole jobs

`check` decides inside its job, which is billed even when it skips. To avoid
starting expensive jobs, call `decide` once per job from an earlier one, after a
checkout with `fetch-depth: 0`:

```yaml
jobs:
  select:
    runs-on: ubuntu-26.04
    permissions:
      actions: read
      contents: read
    outputs:
      device: ${{ steps.device.outputs.relevant }}
    steps:
      - uses: actions/checkout@<sha> # vX.Y.Z
        with:
          fetch-depth: 0
          persist-credentials: false
      - id: device
        uses: AndreaCovelli/repo-baseline/.github/actions/decide@<sha> # vX.Y.Z
        with:
          evidence-key: device
          task: test:device
          paths: |
            app/**
  device:
    needs: select
    if: needs.select.outputs.device == 'true'
    # Runs `check` with `task: test:device`, which records the pass.
```

`decide` takes `paths`, `force`, `task` and `evidence-key` like `check`. A call
from another job must set `evidence-key` to the id of the job that runs `check`,
or to that job's `evidence-key` if it sets one. Its `reused` output is `true`
when only an earlier pass made the job unnecessary: also start the job then if
it seeds a cache.

## Settings and rulesets

`baseline/` describes the repository settings, Actions token permissions, the
requirement to pin actions by full commit SHA, security features, and rulesets
every managed repository should have. The CLI discovers the owner's repositories
whose `renovate.json` extends `github>AndreaCovelli/renovate-config`, skipping
forks and archived repositories.
The root `renovate.json` takes precedence over `.github/renovate.json`. Both
support JSON comments. A parse error stops discovery and identifies the
repository and file. The baseline CLI requires Python 3.12 or later and gh.

```sh
bin/baseline check                    # drift report for every managed repository
bin/baseline check my-repo            # one repository
bin/baseline apply --only settings,security my-repo
bin/baseline apply my-repo            # everything, including rulesets
```

Before making a check such as `Validate` mandatory, `apply` looks for a completed
run of it on the latest default branch commit. If any selected
repository lacks the required result, the batch stops before writing changes.
Enable CI there and wait for the check to finish before retrying.

`check` never changes anything. `apply` needs explicit repository names or
`--all`. Rulesets that the baseline does not manage are reported, never deleted.
