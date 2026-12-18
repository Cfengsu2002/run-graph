# Run Graph

Run Graph runs local commands that depend on each other. Use it when a build,
data prep job, or test suite has independent steps that can run together, but
some of them share a limited resource such as a GPU or a test database.

Install with Python 3.11 or newer on Linux or macOS:

```sh
python -m pip install .
```

Save this plan as `plan.json`:

```json
{
  "version": 1,
  "capacities": {"disk": 1},
  "tasks": [
    {"name": "prepare", "command": ["python", "-c", "open('input.txt', 'w').write('hello')"], "resources": {"disk": 1}},
    {"name": "read", "command": ["python", "-c", "print(open('input.txt').read())"], "dependencies": ["prepare"]}
  ]
}
```

```sh
run-graph plan.json --check
run-graph plan.json --report report.jsonl --parallel 2 --timeout 30
```

The first command validates the plan without running it. The second runs it
in the current directory (override with `--cwd`). Commands are argument arrays.
Each task reserves all its requested resources before it starts. Dependencies
must succeed before their consumers can run. If a task fails or times out, its
dependents are blocked and unrelated tasks continue.

The planner rejects cycles, unknown dependencies and impossible resource
requests before execution. The scheduler tracks ready tasks and releases their
resource tokens on completion. The executor drains both subprocess streams
concurrently and retains only the first 64 KiB of each by default. The JSON Lines
report is replaced atomically and records outcomes, exit codes and captured
output as Base64. Treat reports as private if commands print sensitive data.

Use trusted plans and working directories. Commands run with your permissions
and inherit your environment. Resource tokens do not enforce CPU or memory
limits. A descendant that leaves its POSIX process group may survive cleanup;
if it keeps an output pipe open, the runner closes that pipe after a brief grace
period. Byte counts describe output observed before closure. Execution is local:
there are no retries or checkpoints.

Run the tests with `python -m unittest discover -s tests`. CI also installs the
built wheel and exercises the installed command from outside the checkout.

This project was developed with assistance from OpenAI Codex.
