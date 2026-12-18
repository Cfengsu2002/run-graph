import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.plan = self.root / 'plan.json'
        self.report = self.root / 'report.jsonl'
        self.spec = {'version': 1, 'capacities': {}, 'tasks': [
            {'name': 'a', 'command': [sys.executable, '-c', "from pathlib import Path; print('hello'); Path('ran').touch()"]}]}
        self.plan.write_text(json.dumps(self.spec))

    def run_cli(self, *args):
        return subprocess.run([sys.executable, '-m', 'run_graph', str(self.plan), *args],
                              cwd=self.root, capture_output=True, timeout=10,
                              env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1])})

    def test_check_is_side_effect_free(self):
        result = self.run_cli('--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'valid': True, 'order': ['a']})
        self.assertFalse((self.root / 'ran').exists())
        self.assertFalse(self.report.exists())

    def test_real_execution_writes_binary_safe_report(self):
        result = self.run_cli('--report', str(self.report), '--output-limit', '2')
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(self.report.read_text())
        self.assertEqual(row['outcome'], 'succeeded')
        self.assertEqual(base64.b64decode(row['stdout_base64']), b'he')
        self.assertTrue(row['stdout_truncated'])
        self.assertTrue((self.root / 'ran').exists())
        self.assertEqual(json.loads(result.stdout)['outcomes'], {'succeeded': 1})

    def test_failed_task_reports_blocked_dependent(self):
        self.spec['tasks'][0]['command'] = [sys.executable, '-c', 'raise SystemExit(7)']
        self.spec['tasks'].append({'name': 'b', 'command': ['echo', 'no'], 'dependencies': ['a']})
        self.plan.write_text(json.dumps(self.spec))
        result = self.run_cli('--report', str(self.report))
        self.assertEqual(result.returncode, 1)
        self.assertEqual([json.loads(s)['outcome'] for s in self.report.read_text().splitlines()], ['failed', 'blocked'])

    def test_report_aliases_rejected_before_execution(self):
        original = self.plan.read_bytes()
        linked = self.root / 'linked'
        os.link(self.plan, linked)
        symlink = self.root / 'symlink'
        symlink.symlink_to(self.plan)
        for destination in (self.plan, linked, symlink):
            with self.subTest(destination=destination):
                result = self.run_cli('--report', str(destination))
                self.assertEqual(result.returncode, 2)
                self.assertEqual(self.plan.read_bytes(), original)
                self.assertFalse((self.root / 'ran').exists())

    def test_invalid_runtime_flags_and_missing_report_have_no_side_effects(self):
        for options in ([], ['--parallel', '0'], ['--parallel', '257'], ['--timeout', 'nan'], ['--output-limit', '-1']):
            result = self.run_cli(*options)
            self.assertEqual(result.returncode, 2)
            self.assertFalse((self.root / 'ran').exists())

    def test_invalid_plan_diagnostic_omits_source_content(self):
        self.plan.write_text('private-secret invalid json')
        result = self.run_cli('--check')
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(b'private-secret', result.stderr)
