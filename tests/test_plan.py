import copy
import unittest

from run_graph.plan import InvalidPlan, compile_plan


def task(name, dependencies=(), **kwargs):
    return {'name': name, 'command': ['echo', name], 'dependencies': list(dependencies), **kwargs}


class PlanTests(unittest.TestCase):
    def test_diamond_deterministic_order_and_failure_descendants(self):
        spec = [task('finish', ['left', 'right']), task('right', ['root']),
                task('left', ['root']), task('root'), task('independent')]
        plan = compile_plan(spec, {})
        self.assertEqual(plan.order, ('independent', 'root', 'left', 'right', 'finish'))
        self.assertEqual(plan.order, compile_plan(list(reversed(spec)), {}).order)
        self.assertEqual(plan.descendants('root'), {'left', 'right', 'finish'})
        self.assertEqual(plan.descendants('finish'), set())
        self.assertEqual(plan.descendants('independent'), set())

    def test_long_chain_avoids_recursion(self):
        spec = [task(f't{i}', [f't{i-1}'] if i else []) for i in range(4000)]
        plan = compile_plan(spec, {})
        self.assertEqual(len(plan.order), 4000)
        self.assertEqual(plan.order[-1], 't3999')
        self.assertEqual(len(plan.descendants('t0')), 3999)

    def test_cycles_missing_and_duplicate_dependencies(self):
        for spec in ([task('a', ['a'])], [task('a', ['b']), task('b', ['a'])],
                     [task('a'), task('b', ['missing'])], [task('a'), task('a')],
                     [task('a'), task('b', ['a', 'a'])]):
            with self.subTest(spec=spec), self.assertRaises(InvalidPlan):
                compile_plan(spec, {})

    def test_capacities_and_demands_reject_impossible_admission(self):
        for limits, demand in [({'cpu': True}, {}), ({'cpu': 0}, {}),
                               ({'cpu': 2}, {'cpu': 3}), ({}, {'gpu': 1}),
                               ({'cpu': 2}, {'cpu': -1}), ({'cpu': 2}, {'cpu': 1.0})]:
            with self.subTest(limits=limits, demand=demand), self.assertRaises(InvalidPlan):
                compile_plan([task('a', resources=demand)], limits)
        self.assertEqual(compile_plan([task('a', resources={'cpu': 2})], {'cpu': 2}).capacities['cpu'], 2)

    def test_compilation_copies_and_freezes_caller_data(self):
        spec = [task('a', resources={'cpu': 1}), task('b', ['a'])]
        capacities = {'cpu': 2}
        before = copy.deepcopy(spec)
        plan = compile_plan(spec, capacities)
        self.assertEqual(spec, before)
        spec[0]['command'][0] = 'changed'
        spec[0]['resources']['cpu'] = 100
        spec[1]['dependencies'].clear()
        capacities['cpu'] = 99
        self.assertEqual(plan.tasks['a'].command, ('echo', 'a'))
        self.assertEqual(plan.tasks['b'].dependencies, ('a',))
        self.assertEqual(plan.tasks['a'].resources['cpu'], 1)
        self.assertEqual(plan.capacities['cpu'], 2)
        for mapping in (plan.tasks, plan.capacities, plan.dependents, plan.tasks['a'].resources):
            with self.assertRaises(TypeError):
                mapping['a'] = 0

    def test_invalid_shape_and_commands(self):
        for spec in ([], {}, [task('../escape')], [{'name': 'a', 'command': 'echo a'}],
                     [{'name': 'a', 'command': []}], [{'name': 'a', 'command': ['']}],
                     [{'name': 'a', 'command': ['echo', '\x00']}],
                     [task('a', dependecies=['b'])], [task('a', resources=[])],
                     [{'name': 'a', 'command': ['echo'], 'dependencies': 'b'}]):
            with self.subTest(spec=spec), self.assertRaises(InvalidPlan):
                compile_plan(spec, {})

    def test_argv_preserves_literal_shell_characters(self):
        plan = compile_plan([{'name': 'literal', 'command': ['echo', '$(touch nope)', '', 'a;b']}], {})
        self.assertEqual(plan.tasks['literal'].command, ('echo', '$(touch nope)', '', 'a;b'))
