"""Bounded plan parsing and atomic, private structured reports."""
import base64
import json
import os
import stat
import tempfile
from pathlib import Path

from .plan import InvalidPlan, compile_plan


MAX_PLAN_BYTES = 1024 * 1024


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidPlan('duplicate JSON key')
        result[key] = value
    return result


def _constant(value):
    raise InvalidPlan('nonfinite JSON value')


def load_plan(path):
    """Read at most 1 MiB of strict UTF-8 JSON; never run its commands."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise InvalidPlan('plan must be a regular file')
        raw = handle.read(MAX_PLAN_BYTES + 1)
    if len(raw) > MAX_PLAN_BYTES:
        raise InvalidPlan('plan exceeds 1 MiB')
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique, parse_constant=_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise InvalidPlan('invalid plan JSON') from None
    if not isinstance(value, dict) or set(value) != {'version', 'tasks', 'capacities'}:
        raise InvalidPlan('plan requires version, tasks and capacities')
    if type(value['version']) is not int or value['version'] != 1:
        raise InvalidPlan('unsupported plan version')
    return compile_plan(value['tasks'], value['capacities'])


def report_rows(plan, results):
    """Stable topological ordering; omit commands, environment and working paths."""
    if set(results) != set(plan.tasks):
        raise ValueError('results must cover exactly the plan tasks')
    for name in plan.order:
        result = results[name]
        yield {'task': name, 'outcome': result.outcome, 'returncode': result.returncode,
               'elapsed_seconds': result.elapsed,
               'stdout_base64': base64.b64encode(result.stdout).decode('ascii'),
               'stderr_base64': base64.b64encode(result.stderr).decode('ascii'),
               'stdout_bytes': result.stdout_bytes, 'stderr_bytes': result.stderr_bytes,
               'stdout_truncated': result.stdout_bytes > len(result.stdout),
               'stderr_truncated': result.stderr_bytes > len(result.stderr)}


def write_report(path, plan, results):
    """Replace only after a complete JSON Lines report has been synced.

    The parent directory must be trusted. Report payloads can contain secrets;
    staging and final files use mode 0600. Directory fsync is not performed, so
    replacement is atomic for observers but not a power-loss durability claim.
    """
    target = Path(path)
    fd, temporary = tempfile.mkstemp(prefix='.run-graph-', dir=target.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as handle:
            for row in report_rows(plan, results):
                handle.write(json.dumps(row, allow_nan=False) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
