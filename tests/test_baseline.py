"""Offline tests of bin/baseline; gh is replaced by a fixture and no network is used."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATH = os.environ["PATH"]
FAKE_GH = r"""#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ['CALLS'], 'a') as f:
    f.write(json.dumps(args) + '\n')
if os.environ.get('FAIL') and os.environ['FAIL'] in ' '.join(args):
    sys.exit(1)
def show(data):
    print(json.dumps(data))


if 'graphql' in args:
    if '--paginate' in args:
        show([{'data': {'repositoryOwner': {'repositories': {
            'nodes': json.loads(os.environ['NODES'])}}}}])
    else:
        show({'data': {'repository': {'hasVulnerabilityAlertsEnabled': True}}})
elif any('/check-runs' in x for x in args):
    ready = os.environ.get('READY', '').split()
    done = any(f'repos/fiction/{name}/' in x for name in ready for x in args)
    show({'check_runs': [{'status': 'completed' if done else 'in_progress'}]})
elif any('rulesets?includes_parents=false' in x for x in args):
    show([json.loads(os.environ.get('RULESETS', '[]'))])
elif any('/rulesets/42' in x or '/rulesets/43' in x for x in args):
    path = (os.environ['LIVE_RULESET'] if any('/rulesets/42' in x for x in args)
            else os.environ['RELEASE_RULESET'])
    with open(path) as f:
        print(f.read())
elif '-X' in args:
    pass
elif any('/actions/permissions/workflow' in x for x in args):
    show({'default_workflow_permissions': 'read',
          'can_approve_pull_request_reviews': False})
elif any('/actions/permissions' in x for x in args):
    show({'enabled': True, 'sha_pinning_required': True})
elif any('/automated-security-fixes' in x for x in args):
    show({'enabled': False})
elif any('/immutable-releases' in x for x in args):
    show({'enabled': True})
else:
    print(os.environ.get('INFO', '{}'))
"""


class BaselineTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / "bin", self.root / "bin")
        shutil.copytree(ROOT / "baseline", self.root / "baseline")
        (self.root / "gh").write_text(FAKE_GH)
        (self.root / "gh").chmod(0o755)
        self.calls = self.root / "calls"
        self.live = self.root / "live.json"
        shutil.copy(self.root / "baseline/rulesets/main.json", self.live)
        self.env = {
            "PATH": f"{self.root}:{PATH}",
            "BASELINE_OWNER": "fiction",
            "CALLS": str(self.calls),
            "NODES": json.dumps(
                [
                    {
                        "name": name,
                        "github": None,
                        "root": {"text": '{"extends":["github>fiction/renovate-config"]}'},
                    }
                    for name in ["alpha", "beta"]
                ]
            ),
            "LIVE_RULESET": str(self.live),
            "RELEASE_RULESET": str(self.root / "baseline/rulesets/release-tags.json"),
        }

    def run_baseline(self, *args, **env):
        # Invoke only a disposable copy against the fake gh executable.
        return subprocess.run(
            [str(self.root / "bin/baseline"), *args],
            env=dict(self.env, **env),
            text=True,
            capture_output=True,
            check=False,
        )

    def calls_made(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_invalid_boolean_stops_before_api(self):
        path = self.root / "baseline/settings.json"
        data = json.loads(path.read_text())
        data["security"]["automated_security_fixes"] = "false"
        path.write_text(json.dumps(data))
        result = self.run_baseline("apply", "alpha")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("boolean", result.stderr)
        self.assertEqual(self.calls_made(), [])

    def test_gate_preflights_all_before_writes_and_spaces(self):
        result = self.run_baseline(
            "apply", "--only", "settings, rulesets", "alpha", "beta", READY="alpha"
        )
        self.assertTrue(
            any("repos/fiction/beta/commits/HEAD/check-runs" in call for call in self.calls_made())
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("enable CI", result.stderr)
        self.assertFalse(
            any("-X" in call and call[call.index("-X") + 1] != "GET" for call in self.calls_made())
        )

    def test_live_active_requirement_bypasses_gate(self):
        result = self.run_baseline(
            "apply",
            "--only",
            "rulesets",
            "alpha",
            RULESETS='[{"name":"main","id":42}]',
            FAIL="-X PUT",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(any("-X" in c and "PUT" in c for c in self.calls_made()))
        self.assertFalse(any("check-runs" in " ".join(c) for c in self.calls_made()))

    def test_excluded_live_default_branch_requires_preflight(self):
        data = json.loads(self.live.read_text())
        data["conditions"]["ref_name"]["exclude"] = ["refs/heads/main"]
        self.live.write_text(json.dumps(data))
        result = self.run_baseline(
            "apply",
            "--only",
            "rulesets",
            "alpha",
            RULESETS='[{"name":"main","id":42}]',
        )
        self.assertIn("enable CI", result.stderr)
        self.assertTrue(any("check-runs" in " ".join(c) for c in self.calls_made()))
        self.assertFalse(any("-X" in c and "PUT" in c for c in self.calls_made()))

    def test_inactive_spec_skips_gate_and_malformed_spec_fails(self):
        path = self.root / "baseline/rulesets/main.json"
        data = json.loads(path.read_text())
        data["enforcement"] = "disabled"
        path.write_text(json.dumps(data))
        self.run_baseline("apply", "--only", "rulesets", "alpha", FAIL="-X POST")
        self.assertTrue(any("-X" in c and "POST" in c for c in self.calls_made()))
        self.assertFalse(any("check-runs" in " ".join(c) for c in self.calls_made()))
        self.calls.unlink()
        path.write_text("{")
        result = self.run_baseline("apply", "--only", "rulesets", "alpha")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot parse", result.stderr)
        self.assertFalse(any("-X" in c for c in self.calls_made()))

    def test_api_failure_is_not_silently_success(self):
        result = self.run_baseline("check", FAIL="graphql")
        self.assertNotEqual(result.returncode, 0)
        result = self.run_baseline("check", "alpha", FAIL="actions/permissions")
        self.assertNotEqual(result.returncode, 0)
        result = self.run_baseline("apply", "--only", "rulesets", "alpha", FAIL="check-runs")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any("-X" in c and "POST" in c for c in self.calls_made()))

    def test_drift_exit_status(self):
        settings = json.loads((self.root / "baseline/settings.json").read_text())
        info = dict(settings["repository"], visibility="private")
        result = self.run_baseline(
            "check",
            "alpha",
            INFO=json.dumps(info),
            RULESETS='[{"name":"main","id":42},{"name":"release tags","id":43}]',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "alpha: ok")
        result = self.run_baseline("check", "alpha")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("alpha:", result.stdout)

    def test_false_toggle_uses_delete_and_settings_only_avoids_gate(self):
        result = self.run_baseline(
            "apply",
            "--only",
            "security",
            "alpha",
            INFO='{"visibility":"private"}',
            FAIL="immutable-releases",
        )
        self.assertNotEqual(result.returncode, 0)
        calls = self.calls_made()
        self.assertTrue(
            any(
                "-X" in c and "DELETE" in c and any("automated-security-fixes" in v for v in c)
                for c in calls
            )
        )
        self.assertFalse(any("check-runs" in " ".join(c) for c in calls))

    def test_help_needs_no_api(self):
        result = self.run_baseline("--help", BASELINE_OWNER="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls_made(), [])

    def test_usage_errors_stop_before_api(self):
        for args in (["apply"], ["apply", "--all", "alpha"], ["apply", "--only", "x", "alpha"]):
            with self.subTest(args=args):
                self.assertEqual(self.run_baseline(*args).returncode, 2)
        self.assertEqual(self.calls_made(), [])

    def test_drift_lines(self):
        live = json.loads(self.live.read_text())
        live["enforcement"] = "disabled"
        live["rules"] = [r for r in live["rules"] if r["type"] != "deletion"]
        live["rules"].append({"type": "creation"})
        for rule in live["rules"]:
            if rule["type"] == "pull_request":
                rule["parameters"].update(allowed_merge_methods=["merge"], new_default=True)
        self.live.write_text(json.dumps(live))
        settings = json.loads((self.root / "baseline/settings.json").read_text())
        info = dict(settings["repository"], visibility="private", allow_auto_merge=False)
        result = self.run_baseline(
            "check",
            "alpha",
            INFO=json.dumps(info),
            RULESETS='[{"name":"main","id":42},{"name":"mine","id":44}]',
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                "alpha:",
                "  settings.allow_auto_merge: false -> true",
                "  ruleset 'main' enforcement: disabled -> active",
                "  ruleset 'main' missing rule: deletion",
                "  ruleset 'main' extra rule: creation",
                '  ruleset \'main\' pull_request.allowed_merge_methods: ["merge"] -> ["squash"]',
                "  ruleset 'release tags': missing",
                "  ruleset 'mine': not managed by the baseline",
            ],
        )

    def test_discovery_comments_strings_precedence_and_invalid_config(self):
        settings = json.loads((self.root / "baseline/settings.json").read_text())
        info = json.dumps(dict(settings["repository"], visibility="private"))
        rulesets = '[{"name":"main","id":42},{"name":"release tags","id":43}]'
        extends = '"extends":["github>fiction/renovate-config%s"]}'
        nodes = [
            {
                "name": "Yes",
                "github": None,
                "root": {"text": '{/*comment*/"url":"https://x/\\"//", ' + extends % "#main"},
            },
            {"name": "shadowed", "root": {"text": "{}"}, "github": {"text": "{" + extends % ""}},
            {"name": "nested", "root": None, "github": {"text": "{//hi\n" + extends % ""}},
            {"name": "other", "root": {"text": "{" + extends % "-fork"}, "github": None},
            {"name": "none", "root": None, "github": None},
        ]
        result = self.run_baseline("check", NODES=json.dumps(nodes), INFO=info, RULESETS=rulesets)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["nested: ok", "Yes: ok"])
        for text in ("{/* broken", '{"extends":"x"}', "[]", ""):
            with self.subTest(text=text):
                nodes[0]["root"]["text"] = text
                result = self.run_baseline("check", NODES=json.dumps(nodes))
                self.assertEqual(result.returncode, 2)
                self.assertIn("fiction/Yes: renovate.json", result.stderr)


if __name__ == "__main__":
    unittest.main()
