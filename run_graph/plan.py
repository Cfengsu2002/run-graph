"""Validate an immutable command DAG before any execution side effects."""
import heapq
import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z')


class InvalidPlan(ValueError):
    pass


@dataclass(frozen=True)
class Task:
    name: str
    command: tuple
    dependencies: tuple
    resources: Mapping


@dataclass(frozen=True)
class Plan:
    tasks: Mapping
    capacities: Mapping
    dependents: Mapping
    order: tuple

    def descendants(self, name):
        """Return all downstream tasks, for future failure propagation."""
        if name not in self.tasks:
            raise KeyError(name)
        found = set()
        pending = deque(self.dependents[name])
        while pending:
            item = pending.popleft()
            if item not in found:
                found.add(item)
                pending.extend(self.dependents[item])
        return frozenset(found)


def _name(value):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise InvalidPlan('names must be 1..128 ASCII letters, digits, dots, dashes or underscores')
    return value


def _resources(values):
    if not isinstance(values, Mapping):
        raise InvalidPlan('resources must be a mapping')
    result = {}
    for name, count in values.items():
        _name(name)
        if type(count) is not int or count <= 0:
            raise InvalidPlan('resource quantities must be positive integers')
        result[name] = count
    return result


def compile_plan(spec, capacities):
    """Copy/validate tasks and return a deterministic topological plan.

    Commands are argv arrays, never shell strings. Task demand must fit declared
    capacities. Unknown keys are rejected so misspellings cannot silently alter
    dependency or resource semantics. Graph compilation does not run commands.
    """
    limits = _resources(capacities)
    if not isinstance(spec, (list, tuple)) or not spec:
        raise InvalidPlan('tasks must be a nonempty array')
    tasks = {}
    for item in spec:
        if not isinstance(item, Mapping) or set(item) - {'name', 'command', 'dependencies', 'resources'}:
            raise InvalidPlan('invalid task fields')
        name = _name(item.get('name'))
        if name in tasks:
            raise InvalidPlan('duplicate task name')
        command = item.get('command')
        if (not isinstance(command, (list, tuple)) or not command
                or any(not isinstance(arg, str) or '\x00' in arg for arg in command)
                or not command[0]):
            raise InvalidPlan('command must be a nonempty argv array without NUL')
        dependencies = item.get('dependencies', [])
        if not isinstance(dependencies, (list, tuple)):
            raise InvalidPlan('dependencies must be an array')
        dependencies = tuple(_name(dep) for dep in dependencies)
        if len(set(dependencies)) != len(dependencies):
            raise InvalidPlan('duplicate dependency')
        demand = _resources(item.get('resources', {}))
        if any(resource not in limits or count > limits[resource] for resource, count in demand.items()):
            raise InvalidPlan('task demand exceeds declared capacity')
        tasks[name] = Task(name, tuple(command), dependencies, MappingProxyType(demand))
    dependents = {name: [] for name in tasks}
    degree = {}
    for name, task in tasks.items():
        degree[name] = len(task.dependencies)
        for dependency in task.dependencies:
            if dependency not in tasks:
                raise InvalidPlan('unknown dependency')
            dependents[dependency].append(name)
    ready = [name for name, count in degree.items() if not count]
    heapq.heapify(ready)
    order = []
    # 使用迭代拓扑排序，长依赖链不会耗尽 Python 递归栈。
    while ready:
        name = heapq.heappop(ready)
        order.append(name)
        for child in dependents[name]:
            degree[child] -= 1
            if not degree[child]:
                heapq.heappush(ready, child)
    if len(order) != len(tasks):
        raise InvalidPlan('dependency cycle')
    return Plan(MappingProxyType(tasks), MappingProxyType(limits),
                MappingProxyType({name: tuple(sorted(children)) for name, children in dependents.items()}),
                tuple(order))
