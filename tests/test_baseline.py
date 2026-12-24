#!/usr/bin/env python3
"""Offline regression tests; gh is replaced by a fixture and no network is used."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATH = os.environ['PATH']
FAKE_GH = r'''#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ['CALLS'], 'a') as f:
    f.write(json.dumps(args) + '\n')
if os.environ.get('FAIL') and os.environ['FAIL'] in ' '.join(args):
    sys.exit(1)
if 'graphql' in args:
    if '--paginate' in args:
        nodes = [
            {'name': name,
             'a': {'text': '{"extends":["github>fiction/renovate-config"]}'},
             'b': None}
            for name in ['alpha', 'beta']
        ]
        print(json.dumps({'data': {'repositoryOwner': {
            'repositories': {'nodes': nodes}}}}))
    else:
        print('true')
elif any('/check-runs' in x for x in args):
    alpha = any('repos/fiction/alpha/' in x for x in args)
    print('1' if os.environ.get('ALPHA_READY') and alpha
          else os.environ.get('CHECK_COUNT', '0'))
elif any('rulesets?includes_parents=false' in x for x in args):
    print(os.environ.get('RULESETS', '[]'))
elif any('/rulesets/42' in x or '/rulesets/43' in x for x in args):
    path = (os.environ['LIVE_RULESET'] if any('/rulesets/42' in x for x in args)
            else os.environ['RELEASE_RULESET'])
    with open(path) as f:
        print(f.read())
elif '-X' in args:
    pass
elif any('/actions/permissions/workflow' in x for x in args):
    print('{"default_workflow_permissions":"read","can_approve_pull_request_reviews":false}')
elif any('/actions/permissions' in x for x in args):
    print('{"enabled":true,"sha_pinning_required":true}')
elif any('/automated-security-fixes' in x for x in args):
    print('false')
elif any('/immutable-releases' in x for x in args):
    print('true')
else:
    print(os.environ.get('INFO', '{}'))
'''


class BaselineTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / 'bin', self.root / 'bin')
        shutil.copytree(ROOT / 'baseline', self.root / 'baseline')
        (self.root / 'gh').write_text(FAKE_GH)
        (self.root / 'gh').chmod(0o755)
        self.calls = self.root / 'calls'
        self.live = self.root / 'live.json'
        shutil.copy(self.root / 'baseline/rulesets/main.json', self.live)
        self.env = {
            'PATH': f'{self.root}:{PATH}',
            'BASELINE_OWNER': 'fiction',
            'CALLS': str(self.calls),
            'LIVE_RULESET': str(self.live),
            'RELEASE_RULESET': str(self.root / 'baseline/rulesets/release-tags.json'),
        }

    def run_baseline(self, *args, **env):
        # Invoke only a disposable copy against the fake gh executable.
        return subprocess.run(
            [str(self.root / 'bin/baseline'), *args],
            env=dict(self.env, **env), text=True, capture_output=True,
        )

    def calls_made(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_invalid_boolean_stops_before_api(self):
        path = self.root / 'baseline/settings.json'
        data = json.loads(path.read_text())
        data['security']['automated_security_fixes'] = 'false'
        path.write_text(json.dumps(data))
        result = self.run_baseline('apply', 'alpha')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('boolean', result.stderr)
        self.assertEqual(self.calls_made(), [])

    def test_gate_preflights_all_before_writes_and_spaces(self):
        result = self.run_baseline(
            'apply', '--only', 'settings, rulesets', 'alpha', 'beta', ALPHA_READY='1'
        )
        self.assertTrue(any(
            'repos/fiction/beta/commits/HEAD/check-runs' in call
            for call in self.calls_made()
        ))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('enable CI', result.stderr)
        self.assertFalse(any(
            '-X' in call and call[call.index('-X') + 1] != 'GET'
            for call in self.calls_made()
        ))

    def test_live_active_requirement_bypasses_gate(self):
        result = self.run_baseline(
            'apply', '--only', 'rulesets', 'alpha',
            RULESETS='[{"name":"main","id":42}]', FAIL='-X PUT',
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(any('-X' in c and 'PUT' in c for c in self.calls_made()))
        self.assertFalse(any('check-runs' in ' '.join(c) for c in self.calls_made()))

    def test_excluded_live_default_branch_requires_preflight(self):
        data = json.loads(self.live.read_text())
        data['conditions']['ref_name']['exclude'] = ['refs/heads/main']
        self.live.write_text(json.dumps(data))
        result = self.run_baseline(
            'apply', '--only', 'rulesets', 'alpha',
            RULESETS='[{"name":"main","id":42}]',
        )
        self.assertIn('enable CI', result.stderr)
        self.assertTrue(any('check-runs' in ' '.join(c) for c in self.calls_made()))
        self.assertFalse(any('-X' in c and 'PUT' in c for c in self.calls_made()))

    def test_inactive_spec_skips_gate_and_malformed_spec_fails(self):
        path = self.root / 'baseline/rulesets/main.json'
        data = json.loads(path.read_text())
        data['enforcement'] = 'disabled'
        path.write_text(json.dumps(data))
        self.run_baseline('apply', '--only', 'rulesets', 'alpha', FAIL='-X POST')
        self.assertTrue(any('-X' in c and 'POST' in c for c in self.calls_made()))
        self.assertFalse(any('check-runs' in ' '.join(c) for c in self.calls_made()))
        self.calls.unlink()
        path.write_text('{')
        result = self.run_baseline('apply', '--only', 'rulesets', 'alpha')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot parse', result.stderr)
        self.assertFalse(any('-X' in c for c in self.calls_made()))

    def test_api_failure_is_not_silently_success(self):
        result = self.run_baseline('check', FAIL='graphql')
        self.assertNotEqual(result.returncode, 0)
        result = self.run_baseline('check', 'alpha', FAIL='actions/permissions')
        self.assertNotEqual(result.returncode, 0)
        result = self.run_baseline('apply', '--only', 'rulesets', 'alpha',
                                   FAIL='check-runs')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any('-X' in c and 'POST' in c for c in self.calls_made()))

    def test_drift_exit_status(self):
        settings = json.loads((self.root / 'baseline/settings.json').read_text())
        info = dict(settings['repository'], visibility='private')
        result = self.run_baseline(
            'check', 'alpha', INFO=json.dumps(info),
            RULESETS='[{"name":"main","id":42},{"name":"release tags","id":43}]',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'alpha: ok')
        result = self.run_baseline('check', 'alpha')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('alpha:', result.stdout)

    def test_false_toggle_uses_delete_and_settings_only_avoids_gate(self):
        result = self.run_baseline(
            'apply', '--only', 'security', 'alpha', INFO='{"visibility":"private"}',
            FAIL='immutable-releases',
        )
        self.assertNotEqual(result.returncode, 0)
        calls = self.calls_made()
        self.assertTrue(any(
            '-X' in c and 'DELETE' in c and
            any('automated-security-fixes' in v for v in c) for c in calls
        ))
        self.assertFalse(any('check-runs' in ' '.join(c) for c in calls))


class DiscoveryTest(unittest.TestCase):
    def run_parser(self, nodes):
        return subprocess.run(
            ['python3', str(ROOT / 'bin/managed-repos.py'),
             'github>fiction/renovate-config', 'fiction'],
            input=''.join(json.dumps(n) + '\n' for n in nodes),
            env={'PATH': PATH}, capture_output=True, text=True,
        )

    def test_comments_strings_precedence_and_invalid_config(self):
        nodes = [
            {'name': 'yes', 'a': {'text': '{/*comment*/"url":"https://x/\\\"//", '
             '"extends":["github>fiction/renovate-config#main"]}'}, 'b': None},
            {'name': 'shadowed', 'a': {'text': '{}'},
             'b': {'text': '{"extends":["github>fiction/renovate-config"]}'}},
            {'name': 'nested', 'a': None,
             'b': {'text': '{//hi\n"extends":["github>fiction/renovate-config"]}'}},
        ]
        result = self.run_parser(nodes)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['yes', 'nested'])
        nodes[0]['a']['text'] = '{/* broken'
        result = self.run_parser(nodes)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('fiction/yes: renovate.json', result.stderr)


class FilterTest(unittest.TestCase):
    def test_exclusion_only_and_positive_extglob(self):
        action = (ROOT / '.github/actions/check/action.yml').read_text()
        block = action.split('    - name: Build path filter', 1)[1]
        block = block.split('      run: |\n', 1)[1].split('\n    - name:', 1)[0]
        script = '\n'.join(line[8:] for line in block.splitlines())
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'output'
            env = {'PATH': PATH, 'GITHUB_OUTPUT': str(output),
                   'PATTERNS': ' # comment\n !docs/** \n\n'}
            subprocess.run(['bash', '-e', '-c', script], env=env, check=True)
            result = output.read_text()
            self.assertIn("  - '!docs/**'", result)
            self.assertIn("  - '**'", result)
            output.write_text('')
            env['PATTERNS'] = '!(docs)/**\n!vendor/**'
            subprocess.run(['bash', '-e', '-c', script], env=env, check=True)
            self.assertNotIn("  - '**'", output.read_text())


class LastGreenTest(unittest.TestCase):
    def test_nearest_passing_ancestor_or_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo = root / 'repo'
            git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.com']

            def commit():
                subprocess.run([*git, 'commit', '-q', '--allow-empty', '-m', 'x'], check=True)
                return subprocess.run([*git, 'rev-parse', 'HEAD'], check=True,
                                      capture_output=True, text=True).stdout.strip()

            subprocess.run(['git', 'init', '-q', '-b', 'main', str(repo)], check=True)
            green, red, head = commit(), commit(), commit()
            fake = root / 'gh'
            fake.write_text('''#!/usr/bin/env python3
import json
import os
import sys
args = sys.argv[1:]
if os.environ.get('FAIL'):
    sys.exit(1)
assert 'repos/fiction/example/actions/workflows/ci.yml/runs' in args, args
for want in ('branch=main', 'event=push', 'status=success'):
    assert want in args, args
print(json.dumps(dict(workflow_runs=[
    dict(head_sha=sha) for sha in os.environ['GREEN'].split()])))
''')
            fake.chmod(0o755)
            output = root / 'output'
            env = {'PATH': f'{temp}:{PATH}', 'GITHUB_OUTPUT': str(output),
                   'GITHUB_REPOSITORY': 'fiction/example', 'GITHUB_SHA': head,
                   'GITHUB_REF_NAME': 'main',
                   'GITHUB_WORKFLOW_REF': 'fiction/example/.github/workflows/ci.yml@refs/heads/main'}
            unknown = 'f' * 40
            for want, extra in (
                (green, dict(GREEN=green)),
                (red, dict(GREEN=f'{red} {green}')),
                (green, dict(GREEN=f'{head} {unknown} {green}')),
                ('', dict(GREEN=head)),
                ('', dict(GREEN='')),
                ('', dict(GREEN=green, FAIL='1')),
            ):
                with self.subTest(extra=extra):
                    output.write_text('')
                    result = subprocess.run(
                        [str(ROOT / '.github/actions/last-green/last-green.sh')], cwd=repo,
                        env=dict(env, **extra), capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(f'sha={want}\n', output.read_text())


class TreeTest(unittest.TestCase):
    def test_require_the_successful_pr_merge_on_the_same_base(self):
        with tempfile.TemporaryDirectory() as temp:
            fake = Path(temp) / 'gh'
            fake.write_text('''#!/usr/bin/env python3
import json
import os
import sys
get = os.environ.get
path = sys.argv[2].removeprefix('repos/fiction/example/')
merged = 'a' * 40
if get('FAIL', 'never') in path:
    sys.exit(1)
if path == 'commits/push/pulls':
    data = [dict(number=42, merged_at='today', merge_commit_sha='push',
                 base=dict(ref='main'), head=dict(sha='head'))]
elif path == 'actions/workflows/ci.yml/runs?event=pull_request&head_sha=head':
    data = dict(workflow_runs=[
        dict(id=7, run_number=2, run_attempt=3, status='completed',
             conclusion=get('RUN', 'success')),
        dict(id=6, run_number=1, run_attempt=1, status='completed', conclusion='success')])
elif path == 'actions/runs/7/attempts/3/jobs?per_page=100':
    step = dict(name=get('MARKER', 'Validate PR #42 at ' + merged),
                conclusion=get('STEP', 'success'))
    data = dict(jobs=[dict(name='Validate', conclusion=get('JOB', 'success'), steps=[step])])
elif path == 'git/commits/push':
    data = dict(tree=dict(sha='tree'))
elif path == 'git/commits/' + merged:
    data = dict(tree=dict(sha=get('TREE', 'tree')),
                parents=[dict(sha='base'), dict(sha=get('HEAD', 'head'))])
else:
    sys.exit('unexpected path: ' + path)
print(json.dumps(data))
''')
            fake.chmod(0o755)
            output = Path(temp) / 'output'
            env = {'PATH': temp + ':' + PATH, 'GITHUB_REPOSITORY': 'fiction/example',
                   'GITHUB_SHA': 'push', 'GITHUB_OUTPUT': str(output), 'BEFORE': 'base',
                   'GITHUB_REF_NAME': 'main',
                   'GITHUB_WORKFLOW_REF': 'fiction/example/.github/workflows/ci.yml@refs/heads/main'}
            script = str(ROOT / '.github/actions/tree-validated/tree-validated.sh')

            def run(**extra):
                output.write_text('')
                result = subprocess.run(
                    [script], env=dict(env, **extra), capture_output=True, text=True
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, output.read_text())
                return result.stdout.strip()

            self.assertEqual('validated=true', run())
            for case in (
                dict(FAIL='pulls'), dict(FAIL='jobs'), dict(FAIL='git/commits'),
                dict(CHECK_NAME='Custom'), dict(RUN='failure'), dict(JOB='failure'),
                dict(STEP='skipped'), dict(MARKER='Validate PR #43 at ' + 'a' * 40),
                dict(MARKER='Check'), dict(TREE='different'), dict(BEFORE='other'),
                dict(HEAD='other'),
            ):
                with self.subTest(case=case):
                    self.assertEqual('validated=false', run(**case))


if __name__ == '__main__':
    unittest.main()
