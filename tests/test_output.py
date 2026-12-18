import asyncio
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path

from run_graph.executor import execute
from run_graph.plan import compile_plan


class OutputTests(unittest.TestCase):
    def run_code(self, code, **kwargs):
        with tempfile.TemporaryDirectory() as directory:
            plan = compile_plan([{'name': 'a', 'command': [sys.executable, '-c', code]}], {})
            return asyncio.run(asyncio.wait_for(execute(plan, cwd=directory, **kwargs), 5))['a']

    def test_both_streams_drain_after_capture_limit_without_deadlock(self):
        code = "import os\nfor i in range(128):\n os.write(1,b'A'*16384)\n os.write(2,b'B'*16384)"
        result = self.run_code(code, output_limit=1234)
        self.assertEqual(result.outcome, 'succeeded')
        self.assertEqual(result.stdout, b'A' * 1234)
        self.assertEqual(result.stderr, b'B' * 1234)
        self.assertEqual(result.stdout_bytes, 128 * 16384)
        self.assertEqual(result.stderr_bytes, 128 * 16384)

    def test_zero_capture_still_counts_and_drains(self):
        result = self.run_code("import os; os.write(1,b'hello'); os.write(2,b'error')", output_limit=0)
        self.assertEqual((result.stdout, result.stderr), (b'', b''))
        self.assertEqual((result.stdout_bytes, result.stderr_bytes), (5, 5))

    def test_binary_output_is_not_decoded_or_modified(self):
        result = self.run_code("import os; os.write(1,b'\\x00\\xff\\n'); raise SystemExit(7)")
        self.assertEqual(result.stdout, b'\x00\xff\n')
        self.assertEqual(result.outcome, 'failed')
        self.assertEqual(result.returncode, 7)

    def test_parent_exit_with_descendant_holding_pipes_does_not_hang(self):
        code = "import subprocess,sys; print('parent',flush=True); subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])"
        result = self.run_code(code, timeout=2)
        self.assertEqual(result.outcome, 'succeeded')
        self.assertEqual(result.stdout, b'parent\n')

    def test_detached_descendant_cannot_hold_executor_open(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            code = (
                "import subprocess, sys; from pathlib import Path; "
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
                "start_new_session=True); Path('child.pid').write_text(str(child.pid)); "
                "print('parent', flush=True)"
            )
            plan = compile_plan([{'name': 'a', 'command': [sys.executable, '-c', code]}], {})
            try:
                result = asyncio.run(asyncio.wait_for(execute(plan, cwd=root), 5))['a']
                self.assertEqual(result.outcome, 'succeeded')
                self.assertEqual(result.stdout, b'parent\n')
            finally:
                pid_file = root / 'child.pid'
                if pid_file.exists():
                    try:
                        os.kill(int(pid_file.read_text()), signal.SIGKILL)
                    except ProcessLookupError:
                        pass

    def test_timeout_retains_partial_output(self):
        result = self.run_code("import os,time; os.write(1,b'before'); time.sleep(30)", timeout=.2)
        self.assertEqual(result.outcome, 'timed_out')
        self.assertEqual(result.stdout, b'before')

    def test_invalid_limits_rejected_before_process_launch(self):
        for limit in (-1, True, 1.5, 1024 * 1024 + 1):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.run_code('pass', output_limit=limit)
