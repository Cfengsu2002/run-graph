"""Bounded local POSIX execution driven by the resource scheduler."""
import asyncio
import math
import os
import signal
import time
from dataclasses import dataclass
from types import MappingProxyType

from .scheduler import Scheduler


@dataclass(frozen=True)
class Result:
    outcome: str
    returncode: int | None
    elapsed: float
    stdout: bytes = b''
    stderr: bytes = b''
    stdout_bytes: int = 0
    stderr_bytes: int = 0


def _kill_group(transport):
    try:
        os.killpg(transport.get_pid(), signal.SIGKILL)
    except ProcessLookupError:
        pass


async def _settle(awaitable):
    """Finish cleanup even if the owning task receives repeated cancellation."""
    future = asyncio.ensure_future(awaitable)
    while True:
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            if future.cancelled():
                raise


class _Capture(asyncio.SubprocessProtocol):
    def __init__(self, limit):
        self.limit = limit
        self.prefixes = {1: bytearray(), 2: bytearray()}
        self.totals = {1: 0, 2: 0}
        self.exited = asyncio.Event()
        self.closed = asyncio.Event()

    def pipe_data_received(self, fd, data):
        prefix = self.prefixes[fd]
        self.totals[fd] += len(data)
        prefix.extend(data[:self.limit - len(prefix)])

    def process_exited(self):
        self.exited.set()

    def connection_lost(self, exc):
        self.closed.set()


async def _reap(transport, capture):
    _kill_group(transport)
    await capture.exited.wait()
    try:
        # 脱离进程组的后代可能继续持有管道，限制退出后的等待时间。
        await asyncio.wait_for(capture.closed.wait(), .25)
    except asyncio.TimeoutError:
        pass
    finally:
        transport.close()
    await capture.closed.wait()


async def _run(task, cwd, timeout, output_limit):
    started = time.monotonic()
    transport = None
    outcome = 'failed'
    capture = _Capture(output_limit)
    try:
        loop = asyncio.get_running_loop()
        launch = asyncio.create_task(loop.subprocess_exec(
            lambda: capture, *task.command, cwd=cwd, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        ))
        try:
            transport, _ = await asyncio.shield(launch)
        except asyncio.CancelledError:
            # 创建与句柄交付之间被取消时，仍须取得句柄并回收进程。
            try:
                transport, _ = await _settle(launch)
            except OSError:
                pass
            raise
        try:
            await asyncio.wait_for(capture.exited.wait(), timeout)
            outcome = 'succeeded' if transport.get_returncode() == 0 else 'failed'
        except asyncio.TimeoutError:
            outcome = 'timed_out'
    except OSError:
        outcome = 'failed'
    finally:
        if transport is not None:
            await _settle(_reap(transport, capture))
    return Result(outcome, transport.get_returncode() if transport else None,
                  time.monotonic() - started, bytes(capture.prefixes[1]),
                  bytes(capture.prefixes[2]), capture.totals[1], capture.totals[2])


async def execute(plan, *, cwd, max_parallel=4, timeout=60, output_limit=65536):
    """Run a plan; failed descendants are blocked, independent tasks continue.

    Commands execute with inherited environment in a trusted working directory.
    Output capture keeps a bounded prefix per stream/task. Resource tokens are admission limits, not OS
    CPU/memory enforcement. POSIX process groups cannot contain descendants that
    deliberately escape their group. This is not a sandbox.
    """
    if os.name != 'posix':
        raise ValueError('POSIX is required')
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('timeout must be positive and finite')
    if type(output_limit) is not int or not 0 <= output_limit <= 1024 * 1024:
        raise ValueError('output_limit must be 0..1048576 bytes per stream')
    scheduler = Scheduler(plan, max_parallel)
    results = {}
    running = {}
    try:
        while not scheduler.done:
            for name in scheduler.admit():
                future = asyncio.create_task(_run(plan.tasks[name], cwd, timeout, output_limit))
                running[future] = name
            if not running:
                raise RuntimeError('scheduler made no progress')
            finished, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for future in sorted(finished, key=lambda item: running[item]):
                name = running.pop(future)
                result = future.result()
                results[name] = result
                scheduler.complete(name, result.outcome)
    finally:
        # 协调器被取消或异常退出时，等待每个子任务完成进程清理。
        for future in running:
            future.cancel()
        if running:
            await _settle(asyncio.gather(*running, return_exceptions=True))
    for name, state in scheduler.states.items():
        if name not in results:
            results[name] = Result(state, None, 0.0)
    return MappingProxyType(results)
