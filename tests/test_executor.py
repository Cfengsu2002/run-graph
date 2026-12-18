import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

from run_graph.executor import execute
from run_graph.plan import compile_plan


def task(name, code, dependencies=(), resources=None):
    return {'name': name, 'command': [sys.executable, '-c', code],
            'dependencies': list(dependencies), 'resources': resources or {}}


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_plan(self, specs, capacities=None, **options):
        return asyncio.run(execute(compile_plan(specs, capacities or {}), cwd=self.root, **options))

    def test_dependencies_observe_completed_parent_side_effect(self):
        results = self.run_plan([
            task('parent', "from pathlib import Path; Path('ready').write_text('ok')"),
            task('child', "from pathlib import Path; assert Path('ready').read_text()=='ok'", ['parent']),
        ])
        self.assertEqual({r.outcome for r in results.values()}, {'succeeded'})
        self.assertEqual(results['parent'].returncode, 0)

    def test_independent_processes_actually_overlap(self):
        code = """from pathlib import Path
import time
Path('{own}').touch()
end=time.monotonic()+2
while not Path('{other}').exists():
 if time.monotonic()>end: raise RuntimeError('peer not running')
 time.sleep(.01)
"""
        results = self.run_plan([task('a', code.format(own='a', other='b')),
                                 task('b', code.format(own='b', other='a'))], max_parallel=2, timeout=4)
        self.assertEqual([r.outcome for r in results.values()], ['succeeded', 'succeeded'])

    def test_resource_reservation_serializes_conflicting_commands(self):
        code = """import os,time
fd=os.open('exclusive',os.O_CREAT|os.O_EXCL|os.O_WRONLY)
time.sleep(.03)
os.close(fd)
os.unlink('exclusive')
"""
        results = self.run_plan([task(str(i), code, resources={'gpu': 1}) for i in range(6)],
                                 {'gpu': 1}, max_parallel=6)
        self.assertTrue(all(r.outcome == 'succeeded' for r in results.values()))

    def test_nonzero_and_spawn_failure_block_only_descendants(self):
        specs = [task('a', 'raise SystemExit(9)'), task('child', "raise RuntimeError('must not run')", ['a']),
                 task('z', 'pass'), {'name': 'missing', 'command': [str(self.root / 'no-command')]}]
        results = self.run_plan(specs)
        self.assertEqual(results['a'].returncode, 9)
        self.assertEqual(results['child'].outcome, 'blocked')
        self.assertEqual(results['missing'].outcome, 'failed')
        self.assertIsNone(results['missing'].returncode)
        self.assertEqual(results['z'].outcome, 'succeeded')

    def test_timeout_reaps_process_and_blocks_downstream(self):
        results = self.run_plan([task('slow', 'import time; time.sleep(10)'),
                                 task('after', 'pass', ['slow'])], timeout=.05)
        self.assertEqual(results['slow'].outcome, 'timed_out')
        self.assertLess(results['slow'].returncode, 0)
        self.assertEqual(results['after'].outcome, 'blocked')

    def test_invalid_runtime_options_have_no_side_effects(self):
        specs = [task('a', "from pathlib import Path; Path('unexpected').touch()")]
        for value in (0, -1, True, float('inf'), float('nan')):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.run_plan(specs, timeout=value)
        self.assertFalse((self.root / 'unexpected').exists())
