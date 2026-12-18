"""Exercise the installed executable from an isolated working directory."""
import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def verify(executable):
    executable = Path(executable).absolute()
    environment = dict(os.environ)
    environment.pop('PYTHONPATH', None)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        tasks = [
            {'name': 'prepare', 'command': [sys.executable, '-c',
             "from pathlib import Path; Path('prepared').write_bytes(b'hello')"],
             'resources': {'disk': 1}},
            {'name': 'read', 'dependencies': ['prepare'], 'command': [sys.executable, '-c',
             "import sys; from pathlib import Path; sys.stdout.buffer.write(Path('prepared').read_bytes())"]},
            {'name': 'fail', 'command': [sys.executable, '-c', 'raise SystemExit(7)']},
            {'name': 'blocked', 'dependencies': ['fail'], 'command': [sys.executable, '-c',
             "from pathlib import Path; Path('unexpected').touch()"]},
        ]
        plan = {'version': 1, 'capacities': {'disk': 1}, 'tasks': tasks}
        (root / 'plan.json').write_text(json.dumps(plan), encoding='utf-8')

        def invoke(*args):
            return subprocess.run([executable, 'plan.json', *args], cwd=root, env=environment,
                                  capture_output=True, timeout=15)

        check = invoke('--check')
        assert check.returncode == 0, check.stderr
        order = json.loads(check.stdout)['order']
        assert order == ['fail', 'blocked', 'prepare', 'read'], order
        assert not (root / 'prepared').exists()
        result = invoke('--report', 'report.jsonl', '--parallel', '2', '--output-limit', '3')
        assert result.returncode == 1, result.stderr
        rows = [json.loads(line) for line in (root / 'report.jsonl').read_text().splitlines()]
        assert [row['task'] for row in rows] == order
        assert [row['outcome'] for row in rows] == ['failed', 'blocked', 'succeeded', 'succeeded']
        assert rows[0]['returncode'] == 7
        assert base64.b64decode(rows[-1]['stdout_base64']) == b'hel'
        assert rows[-1]['stdout_bytes'] == 5 and rows[-1]['stdout_truncated']
        assert not (root / 'unexpected').exists()


if __name__ == '__main__':
    verify(sys.argv[1])
    print('Installed command verified outside checkout')
