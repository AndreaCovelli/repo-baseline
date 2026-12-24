"""Offline tests of the decide action, on real git histories and a fake gh."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".github/actions/decide/decide.sh"
WORKFLOW = ".github/workflows/ci.yml"
# Answers from the RESPONSES map of API paths, through the real jq filter.
FAKE_GH = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[2:]
path = next(a for a in args if a.startswith('repos/fiction/example/'))
path = path.removeprefix('repos/fiction/example/')
if path.endswith('/runs'):
    assert path == 'actions/workflows/ci.yml/runs', path
    assert {'branch=main', 'event=push', 'status=success'} <= set(args), args
if path == 'actions/artifacts':
    path = next(a for a in args if a.startswith('name=')).removeprefix('name=')
body = json.loads(os.environ['RESPONSES']).get(path)
if body is None:
    sys.exit(1)
jq = ['jq', '-r', args[args.index('--jq') + 1]]
sys.exit(subprocess.run(jq, input=json.dumps(body), text=True).returncode)
"""


class DecideTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "gh").write_text(FAKE_GH)
        (self.root / "gh").chmod(0o755)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")

    def git(self, *args, cwd=None):
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        command = ["git", *identity, *args]
        result = subprocess.run(
            command, cwd=cwd or self.repo, check=True, capture_output=True, text=True
        )
        return result.stdout.strip()

    def commit(self, *paths):
        for path in paths:
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            with file.open("a") as f:
                f.write("x\n")
        self.git("add", ".")
        self.git("commit", "-q", "--allow-empty", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def run_script(self, event="push", cwd=None, responses=None, **extra):
        cwd = cwd or self.repo
        output = self.root / "output"
        output.write_text("")
        env = {
            "PATH": f"{self.root}:{os.environ['PATH']}",
            "RESPONSES": json.dumps(responses or {}),
            # Hosted runners trust every checkout in the system configuration.
            "GIT_CONFIG_NOSYSTEM": "1",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_REPOSITORY": "fiction/example",
            "GITHUB_WORKFLOW_REF": f"fiction/example/{WORKFLOW}@refs/heads/main",
            "GITHUB_EVENT_NAME": event,
            "GITHUB_REF": "refs/heads/main" if event == "push" else "refs/pull/1/merge",
            "GITHUB_REF_NAME": "main",
            "GITHUB_SHA": self.git("rev-parse", "HEAD"),
            "GITHUB_JOB": "validate",
            "DEFAULT_BRANCH": "main",
            "TASK": "check",
            **dict.fromkeys(("EVIDENCE_KEY", "PATTERNS", "FORCE", "FORCED", "BEFORE"), ""),
            **extra,
        }
        result = subprocess.run(
            [str(SCRIPT)], cwd=cwd, env=env, check=False, capture_output=True, text=True
        )
        self.log = result.stderr + result.stdout
        outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        return result.returncode, outputs

    def decide(self, *args, **kwargs):
        code, outputs = self.run_script(*args, **kwargs)
        self.assertEqual(code, 0, self.log)
        return outputs

    def assert_decision(self, decision, outputs):
        relevant, reused = outputs["relevant"], outputs["reused"]
        got = {("true", "false"): "run", ("false", "true"): "reuse", ("false", "false"): "skip"}
        self.assertEqual(decision, got.get((relevant, reused), (relevant, reused)))

    def test_pull_request_compares_the_merge_with_its_base(self):
        self.commit("src/a.go", "docs/x.md", ".github/workflows/ci.yml")
        self.git("switch", "-q", "-c", "pr")
        self.commit("docs/x.md", ".github/workflows/ci.yml")
        self.git("switch", "-q", "main")
        self.commit("src/a.go")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "pr")
        clones = {}
        for depth in ("1", "2"):
            clones[depth] = self.root / f"depth{depth}"
            url = self.repo.as_uri()
            self.git("clone", "-q", "--depth", depth, url, str(clones[depth]))
        for decision, patterns in (
            ("skip", "**/*.go"),
            ("skip", "go.mod\n  src/**  \n# docs/**\n"),
            ("run", "docs/**"),
            ("run", "**/*.md"),
            ("run", "**/*.yml"),
            ("skip", "*.md"),
            ("run", "!src/**"),
            ("skip", "!docs/**\n!.github/**"),
            ("skip", "docs/**\n!**/*.md"),
            ("run", ""),
            ("run", "\n# comment\n"),
        ):
            with self.subTest(patterns=patterns):
                outputs = self.decide("pull_request", clones["2"], PATTERNS=patterns)
                self.assert_decision(decision, outputs)
                self.assertEqual("false", outputs["default-branch-push"])
        # Without the base, or on another commit, nothing proves a skip.
        for clone, extra in ((clones["1"], {}), (clones["2"], {"GITHUB_SHA": "f" * 40})):
            with self.subTest(clone=clone, extra=extra):
                outputs = self.decide("pull_request", clone, PATTERNS="**/*.go", **extra)
                self.assert_decision("run", outputs)
        outputs = self.decide("pull_request", clones["2"], PATTERNS="**/*.go", FORCE="true")
        self.assert_decision("run", outputs)

    def test_unsupported_patterns_fail_instead_of_never_matching(self):
        self.commit("a")
        for pattern in (
            "*.{js,ts}",
            "!(docs)/**",
            "src/+(a)",
            "(src|lib)/**",
            "**.go",
            "src/**.go",
            "src**/a.go",
            "!**.md",
        ):
            for cwd in (self.repo, self.root):
                with self.subTest(pattern=pattern, cwd=cwd):
                    code, outputs = self.run_script(cwd=cwd, PATTERNS=pattern)
                    self.assertEqual((1, {}), (code, outputs))
                    self.assertIn("Unsupported path pattern", self.log)

    def test_unreadable_checkout_runs_without_evidence(self):
        self.commit("a.go")
        no_git = self.root / "no-git"
        no_git.mkdir()
        for tool in ("bash", "tee"):
            (no_git / tool).symlink_to(shutil.which(tool))
        # Without a name to look for, the API lists every artifact.
        source = {"id": 7, "repository_id": 1, "head_repository_id": 1}
        run = {"event": "pull_request", "conclusion": "success", "path": WORKFLOW}
        responses = {"": {"artifacts": [{"workflow_run": source}]}, "actions/runs/7": run}
        for error, cwd, extra in (
            ("not a git repository", self.root, {}),
            ("dubious ownership", self.repo, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}),
            ("git: command not found", self.repo, {"PATH": str(no_git)}),
        ):
            for event in ("pull_request", "push"):
                for options in ({}, {"PATTERNS": "**/*.md"}, {"FORCE": "true"}):
                    with self.subTest(error=error, event=event, options=options):
                        outputs = self.decide(event, cwd, responses, **extra, **options)
                        self.assert_decision("run", outputs)
                        self.assertEqual("", outputs["evidence"])
                        self.assertRegex(self.log, f"(?m)^::warning::.*{error}")

    def test_submodule_change_always_runs(self):
        old, new = self.commit("a.c"), self.commit("a.c")

        def update(commit):
            self.git("update-index", "--add", "--cacheinfo", f"160000,{commit},sub")
            self.git("commit", "-q", "-m", "submodule")
            return self.git("rev-parse", "HEAD")

        def decide(before, patterns):
            branch = {"GITHUB_REF": "refs/heads/topic", "BEFORE": before}
            return self.decide(PATTERNS=patterns, **branch)

        for ignore in ("none", "all"):
            path = self.repo / ".gitmodules"
            path.write_text(f'[submodule "sub"]\npath = sub\nurl = ./sub\nignore = {ignore}\n')
            self.git("add", ".gitmodules")
            before = update(old)
            changed = update(new)
            for patterns in ("sub/**", "sub/src/**", "**/*.c", "docs/**", "!sub/**"):
                with self.subTest(ignore=ignore, patterns=patterns):
                    self.assert_decision("run", decide(before, patterns))
                    self.assertIn("running, a submodule changed", self.log)
            self.git("commit", "-q", "--allow-empty", "-m", "x")
            (self.repo / "x.md").write_text(ignore)
            self.git("add", "x.md")
            self.git("commit", "-q", "-m", "unrelated")
            with self.subTest(ignore=ignore, patterns="unrelated change"):
                self.assert_decision("skip", decide(changed, "sub/**\n**/*.c"))

    def test_push_compares_with_the_nearest_passing_ancestor(self):
        green = self.commit("a.go")
        red = self.commit("a.go")
        head = self.commit("a.md")

        def runs(*shas):
            entries = [{"head_sha": sha} for sha in shas]
            return {"actions/workflows/ci.yml/runs": {"workflow_runs": entries}}

        for decision, responses, extra in (
            ("skip", runs(red, green), {}),
            ("run", runs(green), {}),
            ("skip", runs(head, "f" * 40, red), {}),
            ("run", runs(head), {}),
            ("run", runs(), {}),
            ("run", {}, {}),
            ("run", runs(red), {"FORCED": "true"}),
        ):
            with self.subTest(responses=responses, extra=extra):
                outputs = self.decide(responses=responses, PATTERNS="**/*.go", **extra)
                self.assert_decision(decision, outputs)
                self.assertEqual("true", outputs["default-branch-push"])

        for decision, before in (("skip", red), ("run", green), ("run", "0" * 40)):
            with self.subTest(before=before):
                branch = {"GITHUB_REF": "refs/heads/topic", "BEFORE": before}
                outputs = self.decide(PATTERNS="**/*.go", **branch)
                self.assert_decision(decision, outputs)
                self.assertEqual("false", outputs["default-branch-push"])
        self.assert_decision("run", self.decide("workflow_dispatch", PATTERNS="**/*.go"))

    def test_push_reuses_a_pull_request_pass_on_the_same_files(self):
        self.commit("a.go")
        self.git("switch", "-q", "-c", "pr")
        self.commit("b.go")
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "pr")
        evidence = self.decide("pull_request")["evidence"]
        self.assertRegex(evidence, "^validated-validate-check-[0-9a-f]{12}-[0-9a-f]{40}$")
        # The squash merge is another commit with the same files.
        self.git("reset", "-q", "--hard", "HEAD^1")
        self.git("merge", "-q", "--squash", "pr")
        self.git("commit", "-q", "-m", "squash")

        def recorded(repository=1, **run):
            run = {
                "event": "pull_request",
                "conclusion": "success",
                "path": f"{WORKFLOW}@refs/pull/1/merge",
                **run,
            }
            source = {"id": 7, "repository_id": 1, "head_repository_id": repository}
            return {evidence: {"artifacts": [{"workflow_run": source}]}, "actions/runs/7": run}

        for decision, responses, extra in (
            ("reuse", recorded(), {}),
            ("reuse", recorded(path=WORKFLOW), {}),
            ("reuse", recorded(), {"FORCED": "true"}),
            ("run", recorded(), {"FORCE": "true"}),
            ("run", recorded(), {"TASK": "other"}),
            ("run", recorded(), {"GITHUB_JOB": "other"}),
            ("run", recorded(), {"EVIDENCE_KEY": "other"}),
            ("reuse", recorded(), {"GITHUB_JOB": "select", "EVIDENCE_KEY": "validate"}),
            ("run", recorded(), {"GITHUB_REF": "refs/heads/topic"}),
            ("run", recorded(repository=2), {}),
            ("run", recorded(repository=None), {}),
            ("run", recorded(event="push"), {}),
            ("run", recorded(conclusion="failure"), {}),
            ("run", recorded(conclusion=None), {}),
            ("run", recorded(path=".github/workflows/other.yml"), {}),
            ("run", {**recorded(), "actions/runs/7": None}, {}),
            ("run", {evidence: {"artifacts": []}}, {}),
            ("run", {}, {}),
        ):
            with self.subTest(responses=responses, extra=extra):
                self.assert_decision(decision, self.decide(responses=responses, **extra))
        self.commit("a.go")
        self.assert_decision("run", self.decide(responses=recorded()))

    def test_calls_with_different_evidence_keys_do_not_share_a_pass(self):
        self.commit("a")
        evidence = self.decide("pull_request", EVIDENCE_KEY="api")["evidence"]
        source = {"id": 7, "repository_id": 1, "head_repository_id": 1}
        run = {"event": "pull_request", "conclusion": "success", "path": WORKFLOW}
        responses = {evidence: {"artifacts": [{"workflow_run": source}]}, "actions/runs/7": run}
        for decision, key in (("reuse", "api"), ("run", "web"), ("run", "")):
            with self.subTest(key=key):
                self.assert_decision(decision, self.decide(responses=responses, EVIDENCE_KEY=key))

    def test_evidence_name_is_valid_and_unambiguous(self):
        self.commit("a")
        names = set()
        calls = (
            ("docs", "check:docs"),
            ("docs", "check-docs"),
            ("test", "unit:api"),
            ("test-unit", "api"),
        )
        for key, task in calls:
            names.add(self.decide(TASK=task, EVIDENCE_KEY=key)["evidence"])
        self.assertEqual(len(calls), len(names))
        for name in names:
            self.assertRegex(name, "^validated-[a-z-]+-[0-9a-f]{12}-[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
