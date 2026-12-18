import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from run_graph.executor import execute
from run_graph.plan import compile_plan


class CancellationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def plan(self, code):
        return compile_plan([{'name': 'a', 'command': [sys.executable, '-c', code]}], {})

    async def wait_file(self, name):
        async with asyncio.timeout(5):
            while not (self.root / name).exists():
                await asyncio.sleep(.005)

    async def test_cancel_running_process_reaps_before_return(self):
        code = "from pathlib import Path; import os,time; Path('pid').write_text(str(os.getpid())); time.sleep(30)"
        running = asyncio.create_task(execute(self.plan(code), cwd=self.root))
        await self.wait_file('pid')
        pid = int((self.root / 'pid').read_text())
        running.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(running, 5)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    async def test_cancellation_during_spawn_handoff_and_repeated_cancel(self):
        loop = asyncio.get_running_loop()
        real_spawn = loop.subprocess_exec
        spawned = asyncio.Event()
        release = asyncio.Event()
        processes = []
        async def delayed_spawn(*args, **kwargs):
            process = await real_spawn(*args, **kwargs)
            processes.append(process[0])
            spawned.set()
            await release.wait()
            return process
        with patch.object(loop, 'subprocess_exec', side_effect=delayed_spawn):
            running = asyncio.create_task(execute(self.plan('import time; time.sleep(30)'), cwd=self.root))
            await asyncio.wait_for(spawned.wait(), 5)
            running.cancel()
            await asyncio.sleep(.01)
            running.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(running, 5)
        self.assertIsNotNone(processes[0].get_returncode())
        with self.assertRaises(ProcessLookupError):
            os.kill(processes[0].get_pid(), 0)

    async def test_timeout_kills_same_group_descendant(self):
        child = "import time; from pathlib import Path; Path('child_ready').touch(); time.sleep(.6); Path('escaped_work').touch()"
        code = f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{child!r}]); time.sleep(30)"
        running = asyncio.create_task(execute(self.plan(code), cwd=self.root, timeout=.3))
        await self.wait_file('child_ready')
        result = await asyncio.wait_for(running, 5)
        self.assertEqual(result['a'].outcome, 'timed_out')
        await asyncio.sleep(.65)
        self.assertFalse((self.root / 'escaped_work').exists())

    async def test_successful_parent_does_not_leave_descendant_work(self):
        child = "import time; from pathlib import Path; Path('child_ready').touch(); time.sleep(.6); Path('escaped_work').touch()"
        code = f"import subprocess,sys,time; from pathlib import Path; subprocess.Popen([sys.executable,'-c',{child!r}]);\nwhile not Path('child_ready').exists(): time.sleep(.005)"
        result = await execute(self.plan(code), cwd=self.root)
        self.assertEqual(result['a'].outcome, 'succeeded')
        await asyncio.sleep(.65)
        self.assertFalse((self.root / 'escaped_work').exists())
