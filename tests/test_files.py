import base64
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from run_graph.executor import Result
from run_graph.files import MAX_PLAN_BYTES, load_plan, report_rows, write_report
from run_graph.plan import InvalidPlan, compile_plan


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'plan.json'
        self.value = {'version': 1, 'capacities': {'cpu': 2}, 'tasks': [
            {'name': 'b', 'command': ['echo', 'b'], 'dependencies': ['a']},
            {'name': 'a', 'command': ['echo', 'a'], 'resources': {'cpu': 1}}]}

    def test_strict_loading_does_not_execute_commands(self):
        self.path.write_text(json.dumps(self.value))
        plan = load_plan(self.path)
        self.assertEqual(plan.order, ('a', 'b'))
        self.assertEqual(plan.capacities, {'cpu': 2})
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_malformed_ambiguous_and_oversized_plans(self):
        invalid = [b'{', b'\xff', b'{"version":1,"version":1}',
                   b'{"version":NaN}', b'[' * 2000,
                   b' ' * (MAX_PLAN_BYTES + 1)]
        for data in invalid:
            with self.subTest(data=data[:50]):
                self.path.write_bytes(data)
                with self.assertRaises(InvalidPlan):
                    load_plan(self.path)
        for change in ({'version': True}, {'version': 2}, {'extra': 1}):
            self.path.write_text(json.dumps({**self.value, **change}))
            with self.assertRaises(InvalidPlan):
                load_plan(self.path)

    def test_symlink_and_fifo_are_not_followed_or_blocked(self):
        source = self.root / 'source'
        source.write_text(json.dumps(self.value))
        self.path.symlink_to(source)
        with self.assertRaises(OSError):
            load_plan(self.path)
        self.path.unlink()
        os.mkfifo(self.path)
        with self.assertRaises(InvalidPlan):
            load_plan(self.path)

    def results(self):
        return {'b': Result('blocked', None, 0),
                'a': Result('failed', 9, .25, b'\xff', b'', 40, 0)}

    def test_report_has_stable_order_binary_data_and_explicit_truncation(self):
        plan = compile_plan(self.value['tasks'], self.value['capacities'])
        target = self.root / 'report.jsonl'
        target.write_text('old')
        write_report(target, plan, self.results())
        rows = [json.loads(line) for line in target.read_text().splitlines()]
        self.assertEqual([r['task'] for r in rows], ['a', 'b'])
        self.assertEqual(base64.b64decode(rows[0]['stdout_base64']), b'\xff')
        self.assertTrue(rows[0]['stdout_truncated'])
        self.assertFalse(rows[0]['stderr_truncated'])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(rows[1]['outcome'], 'blocked')

    def test_failed_serialization_sync_or_replace_preserves_previous_report(self):
        plan = compile_plan(self.value['tasks'], self.value['capacities'])
        target = self.root / 'report.jsonl'
        target.write_bytes(b'previous')
        broken = self.results()
        broken['a'] = Result('failed', 1, float('nan'))
        with self.assertRaises(ValueError):
            write_report(target, plan, broken)
        for operation in ('fsync', 'replace'):
            with patch('run_graph.files.os.' + operation, side_effect=OSError('injected')):
                with self.assertRaises(OSError):
                    write_report(target, plan, self.results())
            self.assertEqual(target.read_bytes(), b'previous')
            self.assertEqual(list(self.root.glob('.run-graph-*')), [])

    def test_incomplete_results_cannot_publish_partial_report(self):
        plan = compile_plan(self.value['tasks'], self.value['capacities'])
        with self.assertRaises(ValueError):
            list(report_rows(plan, {}))
