"""Single-owner task state machine and named-resource admission."""
from types import MappingProxyType


class Scheduler:
    """Reserve resources before launching; complete even failed launches.

    Admission is lexicographic among ready tasks that fit available resources.
    It is work-conserving, not an optimal makespan algorithm. This class owns no
    processes and is intentionally not thread safe; one coordinator drives it.
    """
    def __init__(self, plan, max_parallel=4):
        if type(max_parallel) is not int or max_parallel < 1:
            raise ValueError('max_parallel must be a positive integer')
        self.plan = plan
        self.max_parallel = max_parallel
        self._states = {name: 'pending' for name in plan.tasks}
        self._available = dict(plan.capacities)
        self._running = set()
        self._remaining = {name: len(task.dependencies) for name, task in plan.tasks.items()}
        self._ready = {name for name, count in self._remaining.items() if not count}
        self._cancelled = False

    @property
    def states(self):
        return MappingProxyType(dict(self._states))

    @property
    def available(self):
        return MappingProxyType(dict(self._available))

    @property
    def done(self):
        return all(state not in ('pending', 'running') for state in self._states.values())

    def admit(self):
        """Mark fitting ready tasks running and return their names."""
        admitted = []
        for name in sorted(self._ready):
            if len(self._running) >= self.max_parallel:
                break
            demand = self.plan.tasks[name].resources
            if any(self._available[key] < count for key, count in demand.items()):
                continue
            for key, count in demand.items():
                self._available[key] -= count
            self._ready.remove(name)
            self._states[name] = 'running'
            self._running.add(name)
            admitted.append(name)
        return tuple(admitted)

    def complete(self, name, outcome):
        """Release a reservation once; block descendants of unsuccessful tasks."""
        if outcome not in ('succeeded', 'failed', 'timed_out', 'cancelled'):
            raise ValueError('invalid task outcome')
        if name not in self._running:
            raise ValueError('task is not running')
        self._running.remove(name)
        self._states[name] = outcome
        for key, count in self.plan.tasks[name].resources.items():
            self._available[key] += count
        if outcome == 'succeeded':
            for child in self.plan.dependents[name]:
                self._remaining[child] -= 1
                if self._remaining[child] == 0 and self._states[child] == 'pending':
                    self._ready.add(child)
        else:
            for child in self.plan.descendants(name):
                if self._states[child] == 'pending':
                    self._states[child] = 'blocked'
                    self._ready.discard(child)

    def cancel_pending(self):
        """Stop admission; caller must terminate/reap running processes separately."""
        self._cancelled = True
        self._ready.clear()
        for name, state in self._states.items():
            if state == 'pending':
                self._states[name] = 'cancelled'
        return tuple(sorted(self._running))
