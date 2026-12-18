import random
import unittest

from run_graph.plan import compile_plan
from run_graph.scheduler import Scheduler


def task(name, dependencies=(), **resources):
    return {'name': name, 'command': ['echo', name], 'dependencies': list(dependencies), 'resources': resources}


class SchedulerTests(unittest.TestCase):
    def test_diamond_waits_for_both_parents(self):
        scheduler = Scheduler(compile_plan([task('a'), task('b', ['a']), task('c', ['a']),
                                             task('d', ['b', 'c'])], {}), 2)
        self.assertEqual(scheduler.admit(), ('a',))
        scheduler.complete('a', 'succeeded')
        self.assertEqual(scheduler.admit(), ('b', 'c'))
        scheduler.complete('b', 'succeeded')
        self.assertEqual(scheduler.admit(), ())
        scheduler.complete('c', 'succeeded')
        self.assertEqual(scheduler.admit(), ('d',))
        scheduler.complete('d', 'succeeded')
        self.assertTrue(scheduler.done)

    def test_resource_fit_skips_large_task_without_blocking_smaller_ready_work(self):
        scheduler = Scheduler(compile_plan([task('a', cpu=2), task('b', cpu=2), task('c', cpu=1)], {'cpu': 3}), 3)
        self.assertEqual(scheduler.admit(), ('a', 'c'))
        self.assertEqual(scheduler.available, {'cpu': 0})
        scheduler.complete('a', 'failed')
        self.assertEqual(scheduler.admit(), ('b',))
        scheduler.complete('b', 'succeeded')
        scheduler.complete('c', 'succeeded')
        self.assertEqual(scheduler.available, {'cpu': 3})

    def test_failure_blocks_transitive_dependents_but_keeps_independent_work(self):
        scheduler = Scheduler(compile_plan([task('a'), task('b', ['a']), task('c', ['b']), task('z')], {}), 1)
        self.assertEqual(scheduler.admit(), ('a',))
        scheduler.complete('a', 'timed_out')
        self.assertEqual(scheduler.states['b'], 'blocked')
        self.assertEqual(scheduler.states['c'], 'blocked')
        self.assertEqual(scheduler.admit(), ('z',))
        scheduler.complete('z', 'succeeded')
        self.assertTrue(scheduler.done)

    def test_invalid_completion_never_releases_resources_twice(self):
        scheduler = Scheduler(compile_plan([task('a', cpu=1)], {'cpu': 1}))
        with self.assertRaises(ValueError):
            scheduler.complete('a', 'succeeded')
        scheduler.admit()
        with self.assertRaises(ValueError):
            scheduler.complete('a', 'typo')
        self.assertEqual(scheduler.available, {'cpu': 0})
        scheduler.complete('a', 'succeeded')
        with self.assertRaises(ValueError):
            scheduler.complete('a', 'succeeded')
        self.assertEqual(scheduler.available, {'cpu': 1})

    def test_cancel_pending_retains_reservations_until_running_processes_finish(self):
        scheduler = Scheduler(compile_plan([task('a', cpu=1), task('b', ['a']), task('c')], {'cpu': 1}), 1)
        scheduler.admit()
        self.assertEqual(scheduler.cancel_pending(), ('a',))
        self.assertEqual(scheduler.admit(), ())
        self.assertEqual(scheduler.available, {'cpu': 0})
        scheduler.complete('a', 'succeeded')
        self.assertEqual(scheduler.admit(), ())
        self.assertEqual(scheduler.states['b'], 'cancelled')
        self.assertTrue(scheduler.done)
        self.assertEqual(scheduler.available, {'cpu': 1})

    def test_random_dags_preserve_dependency_and_resource_invariants(self):
        for seed in range(30):
            rng = random.Random(seed)
            specs = [task(f't{i:03}', [f't{j:03}' for j in range(i) if rng.random() < .08],
                          cpu=rng.randint(1, 3), io=rng.randint(1, 2)) for i in range(50)]
            plan = compile_plan(specs, {'cpu': 5, 'io': 3})
            scheduler = Scheduler(plan, 4)
            running = set()
            while not scheduler.done:
                for name in scheduler.admit():
                    self.assertTrue(all(scheduler.states[d] == 'succeeded' for d in plan.tasks[name].dependencies))
                    running.add(name)
                self.assertTrue(running)
                self.assertLessEqual(len(running), 4)
                for key, capacity in plan.capacities.items():
                    used = sum(plan.tasks[n].resources.get(key, 0) for n in running)
                    self.assertLessEqual(used, capacity)
                    self.assertEqual(scheduler.available[key] + used, capacity)
                name = rng.choice(sorted(running))
                running.remove(name)
                scheduler.complete(name, 'failed' if rng.random() < .08 else 'succeeded')
            self.assertEqual(scheduler.available, plan.capacities)

    def test_invalid_parallelism_and_read_only_state(self):
        plan = compile_plan([task('a')], {})
        for value in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                Scheduler(plan, value)
        scheduler = Scheduler(plan)
        snapshot = scheduler.states
        with self.assertRaises(TypeError):
            snapshot['a'] = 'succeeded'
        scheduler.admit()
        self.assertEqual(snapshot['a'], 'pending')
