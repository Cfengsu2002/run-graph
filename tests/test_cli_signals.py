import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from run_graph.cli import _execute_interruptibly
from run_graph.plan import compile_plan


class CliSignalTests(unittest.TestCase):
    def test_real_signals_reap_child_and_preserve_existing_report(self):
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signum=signum), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                plan = root / 'plan.json'
                report = root / 'report.jsonl'
                report.write_bytes(b'previous report')
                code = "import os,time; from pathlib import Path; Path('pid').write_text(str(os.getpid())); time.sleep(30)"
                plan.write_text(json.dumps({'version': 1, 'capacities': {}, 'tasks': [
                    {'name': 'slow', 'command': [sys.executable, '-c', code]},
                    {'name': 'after', 'dependencies': ['slow'], 'command': [sys.executable, '-c', "from pathlib import Path; Path('unexpected').touch()"]}]}))
                process = subprocess.Popen([sys.executable, '-m', 'run_graph', str(plan), '--report', str(report)],
                                           cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1])})
                try:
                    end = time.monotonic() + 5
                    while not (root / 'pid').exists():
                        if process.poll() is not None or time.monotonic() > end:
                            self.fail('command never started')
                        time.sleep(.005)
                    pid = int((root / 'pid').read_text())
                    process.send_signal(signum)
                    stdout, stderr = process.communicate(timeout=5)
                    self.assertEqual(process.returncode, 128 + signum, stderr)
                    self.assertEqual(stdout, b'')
                    self.assertEqual(report.read_bytes(), b'previous report')
                    self.assertFalse((root / 'unexpected').exists())
                    self.assertEqual(list(root.glob('.run-graph-*')), [])
                    with self.assertRaises(ProcessLookupError):
                        os.kill(pid, 0)
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.communicate()

    def test_signal_handlers_restored_on_success_and_failure(self):
        plan = compile_plan([{'name': 'a', 'command': ['echo']}], {})
        handler = lambda *_: None
        previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
        try:
            for signum in previous:
                signal.signal(signum, handler)
            for failure in (False, True):
                async def fake_execute(*args, **kwargs):
                    if failure:
                        raise RuntimeError('injected')
                    return {}
                with patch('run_graph.cli.execute', side_effect=fake_execute):
                    if failure:
                        with self.assertRaises(RuntimeError):
                            asyncio.run(_execute_interruptibly(plan))
                    else:
                        self.assertEqual(asyncio.run(_execute_interruptibly(plan)), {})
                for signum in previous:
                    self.assertIs(signal.getsignal(signum), handler)
        finally:
            for signum, old in previous.items():
                signal.signal(signum, old)
