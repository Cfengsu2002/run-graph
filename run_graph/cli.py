"""Validate or execute a trusted local command plan."""
import argparse
import asyncio
import json
import math
import os
import signal
import threading
import sys
from pathlib import Path

from .executor import execute
from .files import load_plan, write_report
from .plan import InvalidPlan


def _parallel(value):
    number = int(value)
    if not 1 <= number <= 256:
        raise argparse.ArgumentTypeError('parallelism must be 1..256')
    return number


def _timeout(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('timeout must be positive and finite')
    return number


def _output(value):
    number = int(value)
    if not 0 <= number <= 1048576:
        raise argparse.ArgumentTypeError('output limit must be 0..1048576')
    return number


class _Interrupted(Exception):
    def __init__(self, signum):
        self.signum = signum


async def _execute_interruptibly(plan, **options):
    loop = asyncio.get_running_loop()
    owner = asyncio.current_task()
    caught = []
    previous = {}
    def interrupt(signum):
        if not caught:
            caught.append(signum)
        owner.cancel()
    try:
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous[signum] = signal.getsignal(signum)
                loop.add_signal_handler(signum, interrupt, signum)
        try:
            return await execute(plan, **options)
        except asyncio.CancelledError:
            if caught:
                raise _Interrupted(caught[0]) from None
            raise
    finally:
        for signum, handler in previous.items():
            loop.remove_signal_handler(signum)
            signal.signal(signum, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Run a trusted local command DAG (POSIX).')
    parser.add_argument('plan')
    parser.add_argument('--check', action='store_true', help='validate without executing commands')
    parser.add_argument('--cwd', default='.', help='trusted working directory; defaults to current directory')
    parser.add_argument('--report', help='JSON Lines report destination required for execution')
    parser.add_argument('--parallel', type=_parallel, default=4)
    parser.add_argument('--timeout', type=_timeout, default=60)
    parser.add_argument('--output-limit', type=_output, default=65536)
    args = parser.parse_args(argv)
    if not args.check and not args.report:
        parser.error('--report is required for execution')
    try:
        plan = load_plan(args.plan)
        if args.check:
            print(json.dumps({'valid': True, 'order': list(plan.order)}))
            return 0
        source = Path(args.plan).resolve()
        target = Path(args.report).absolute()
        # 拒绝输入别名和符号链接目标，避免报告覆盖计划文件。
        if (target.is_symlink() or target.resolve() == source
                or (target.exists() and os.path.samefile(source, target))):
            raise InvalidPlan('report aliases input')
        if not target.parent.is_dir() or not Path(args.cwd).is_dir():
            raise InvalidPlan('missing working or report directory')
        results = asyncio.run(_execute_interruptibly(plan, cwd=args.cwd, max_parallel=args.parallel,
                                      timeout=args.timeout, output_limit=args.output_limit))
        write_report(target, plan, results)
        counts = {}
        for result in results.values():
            counts[result.outcome] = counts.get(result.outcome, 0) + 1
        print(json.dumps({'tasks': len(results), 'outcomes': counts}, sort_keys=True))
        return 0 if all(r.outcome == 'succeeded' for r in results.values()) else 1
    except InvalidPlan:
        print('invalid plan or report destination', file=sys.stderr)
        return 2
    except _Interrupted as interrupted:
        print('execution interrupted; running processes cleaned up', file=sys.stderr)
        return 128 + interrupted.signum
    except KeyboardInterrupt:
        print('execution interrupted', file=sys.stderr)
        return 130
    except (OSError, ValueError):
        print('plan or report operation failed; commands may have executed', file=sys.stderr)
        return 3
