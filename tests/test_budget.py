from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from axiom import compile_fn, discover_plan, parse
from benchmarks.bench_budget import basis, power, single
from bootstrap import generate, OUTPUT, ROOT
from src.discovery import discover
from src.generalize import pair_limit, trials
from src.rulebook import ADAPTIVE, FORMAT, read_book


class BudgetTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'rules.json'

    def test_generated_policy_and_reference(self):
        self.assertEqual(generate(), OUTPUT.read_text())
        source = parse((ROOT / 'bootstrap/search_budget.ax').read_text())
        staged = compile_fn(source, 'staged')
        for n in range(5):
            for bits in product((0, 1), repeat=n):
                padded = (1,)*(4-n) + bits
                expected = 4 + 6*sum(padded)
                self.assertEqual(pair_limit(bits), expected)
                self.assertEqual(staged(padded), expected)

    def test_persist_misses_recover_and_reuse(self):
        for k in (1, 2):
            discover_plan(single(power(k)), rules=self.path)
        self.assertEqual(json.loads(self.path.read_text())['format'], FORMAT)
        for k, limit in zip(range(3, 7), (28, 22, 16, 10)):
            p, = discover_plan(single(power(k)), rules=self.path).pieces
            self.assertEqual(p.limit, limit)
            self.assertIsNone(p.proposal)
        self.assertEqual(read_book(self.path)[1], (0, 0, 0, 0))
        graph = single(power(6)+'+'+power(5))
        plan = discover_plan(graph, rules=self.path)
        p, = plan.pieces
        self.assertEqual((p.limit, p.attempts), (4, 1))
        self.assertIn('pair search: 1 tried, limit 4', plan.report())
        self.assertEqual(pair_limit(read_book(self.path)[1]), 10)
        before = self.path.read_bytes()
        cached = discover_plan(graph, rules=self.path)
        self.assertFalse(cached.pieces[0].samples)
        self.assertEqual(self.path.read_bytes(), before)

    def test_late_hit_missed_safely(self):
        rules = basis()
        graph = single('x+x*x')
        sample = compile_fn(graph, 'auto')
        full = discover(graph, sample, rules)
        short = discover(graph, sample, rules, history=(0,)*4)
        self.assertEqual(full.pieces[0].attempts, 28)
        self.assertIsNotNone(full.pieces[0].proposal)
        self.assertEqual(short.pieces[0].attempts, 4)
        self.assertIsNone(short.pieces[0].proposal)
        self.assertEqual(short.emit(), full.emit())
        self.assertEqual(short.emit(), discover_plan(graph).emit())

    def test_useful_sources_promoted(self):
        for k in (1, 2, 3):
            discover_plan(single(power(k)), rules=self.path)
        before, _ = read_book(self.path)
        p, = discover_plan(single('x+x*x'), rules=self.path).pieces
        after, history = read_book(self.path)
        self.assertEqual(p.attempts, 3)
        self.assertEqual(after[-3:-1], before[:2])
        self.assertEqual(history, (0, 1))

    def test_singular_pairs_also_count(self):
        self.assertEqual(list(trials([(0, i) for i in range(1, 9)], 1, (5, 8), 4)),
                         [None]*4)

    def test_invalid_history_preserves_file(self):
        for bad in (None, '1010', [True], [0.0], [2], [-1], [0]*5):
            raw = json.dumps(dict(format=ADAPTIVE, rules=[], history=bad))
            self.path.write_text(raw)
            with self.assertRaises(ValueError):
                discover_plan(single('x'), rules=self.path)
            self.assertEqual(self.path.read_text(), raw)

    def test_no_attempt_without_two_sources(self):
        discover_plan(single('x'), rules=self.path)
        discover_plan(single('x*x'), rules=self.path)
        self.assertEqual(read_book(self.path)[1], ())
