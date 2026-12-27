from fractions import Fraction
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from axiom import compile_fn, discover_plan, parse
from src.discovery import MIN_INPUT, STOP, discover
from src.generalize import proposals
from src.rulebook import read_rules

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    return parse((ROOT / name).read_text())


class GeneralizationTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'rules.json'
        for name in ('examples/triangular.ax', 'examples/squares.ax'):
            discover_plan(load(name), rules=self.path)
        self.rules = read_rules(self.path)

    def test_first_encounter_then_exact_reuse(self):
        graph = load('examples/weighted.ax')
        cold = discover_plan(graph)
        self.assertNotIn(cold.pieces[-1].coeffs, self.rules)
        inferred = discover_plan(graph, rules=self.path)
        self.assertEqual([p.samples for p in inferred.pieces], [(), (5, 21)])
        self.assertEqual(inferred.pieces[-1].proposal.weights, (3, 2))
        self.assertIn('generalized:', inferred.report())
        self.assertEqual(inferred.emit(), cold.emit())
        with patch('axiom.compile_fn', side_effect=AssertionError):
            cached = discover_plan(graph, rules=self.path)
        self.assertEqual(cached.emit(), cold.emit())
        self.assertNotIn('generalized:', cached.report())

    def test_two_matching_points_can_lie(self):
        graph = parse('fn f(n:i32){range(1,n+1).map(x=>x*x*x).sum()}')
        wrong = next(proposals(self.rules, 1, (1, 9)))
        self.assertEqual(wrong.weights, (3, -2))
        calls = []
        def sample(n):
            calls.append(n)
            return sum(i**3 for i in range(1, n+1))
        plan = discover(graph, sample, self.rules)
        self.assertEqual(calls, [1, 2, 3, 4, 5])
        self.assertIsNone(plan.pieces[-1].proposal)
        self.assertNotEqual(plan.pieces[-1].coeffs, wrong.coeffs)
        self.assertEqual(plan.emit(), discover_plan(graph).emit())

    def test_dependent_and_bounded_search(self):
        rules = [(0,), (0, 1), (0, 2), (1,)*10, (2**65,)]
        self.assertEqual(list(proposals(rules, 1, (2, 5))), [])
        self.assertLessEqual(len(list(proposals([(i, 1) for i in range(100)],
                                                 1, (7, 13)))), 28)

    def test_rational_weights(self):
        result = next(proposals([(0, 2), (0, 0, 3)], 1, (2, 6)))
        self.assertEqual(result.weights, (Fraction(1, 3), Fraction(1, 2)))
        self.assertEqual(result.coeffs, (0, 1, 1))

    def test_search_continues_after_wrong_pair(self):
        plan = discover(load('examples/weighted.ax'), lambda n: 5 if n == 1 else 21,
                        self.rules + ((1,),))
        self.assertEqual(plan.pieces[-1].proposal.weights, (3, 2))

    def test_signed_combinations(self):
        rng = Random(14)
        for _ in range(30):
            a, b = rng.sample([i for i in range(-12, 13) if i], 2)
            graph = parse(f'fn f(n:i32){{range(1,n+1).map(x=>{a}*x+{b}*x*x).sum()}}')
            plan = discover(graph, compile_fn(graph, 'auto'), self.rules)
            self.assertEqual(plan.pieces[-1].proposal.weights, (b, a))
            self.assertEqual(plan.emit(), discover_plan(graph).emit())

    def test_boundaries(self):
        fn = compile_fn(load('examples/weighted.ax'), 'discover', rules=self.path)
        for n in (MIN_INPUT, -1, 0, 1, 2, 3, 10, STOP-1):
            m = max(n, 0)
            self.assertEqual(fn(n), m*(m+1)*(2*m+3)//2)
