import ast
from collections import Counter
from itertools import combinations
import subprocess
import sys
import unittest
from unittest.mock import patch

from src import _count_policy
from axiom import compile_fn
from bootstrap import ROOT, seed_count, verify_policy
from src.bounds import Choice, Fact, analyze_bounds, count_decision
from src.frontend import parse
from src.fusion import lower
from src.native import kernel
from src.pushdown import pushdown


def plan(stages):
    return parse('fn f(a:[i32]){a'+stages+'.sum()}')


class CountPolicyTests(unittest.TestCase):
    def test_all_inputs(self):
        p = parse((ROOT/'bootstrap/count_policy.ax').read_text())
        staged = compile_fn(p, 'staged')
        auto = compile_fn(p, 'auto')
        results = Counter()
        for n in range(len(Fact)+1):
            for facts in combinations([x.value for x in Fact], n):
                expected = seed_count(facts)
                self.assertEqual(_count_policy.main(facts), expected)
                self.assertEqual(staged(facts), expected)
                self.assertEqual(auto(facts), expected)
                results[expected] += 1
        self.assertEqual(sum(results.values()), 256)
        self.assertEqual(set(results), set(Choice))
        tree = ast.parse(lower(p, 'auto'))
        self.assertEqual(sum(isinstance(node, ast.For) for node in ast.walk(tree)), 1)

    def test_guard_order(self):
        self.assertEqual(_count_policy.main([1,4]), Choice.KEEP)
        self.assertEqual(_count_policy.main([2,4]), Choice.KEEP)
        self.assertEqual(_count_policy.main([4,6]), Choice.RETURN_ZERO)
        self.assertEqual(_count_policy.main([6,7,8]), Choice.KEEP)
        with self.assertRaisesRegex(ValueError, 'count policy mismatch'):
            verify_policy(lambda facts: Choice.RETURN_ZERO if 4 in facts else seed_count(facts))

    def test_actual_proofs(self):
        cases = [
            ('', Choice.KEEP),
            ('.map(x=>x*0)', Choice.RETURN_ZERO),
            ('.filter(x=>x<0).filter(x=>x>0)', Choice.RETURN_ZERO),
            ('.map(x=>x*0+5)', Choice.USE_LENGTH),
            ('.filter(x=>x==2).map(x=>x*-3)', Choice.COUNT_VALUE),
            ('.filter(x=>x!=1).map(x=>x*0+2)', Choice.COUNT_MATCHES),
            ('.map(x=>x*-2147483648)'*2+'.map(x=>x*0)', Choice.KEEP),
            ('.filter(x=>x==-2147483648).map(x=>x*-2147483648).map(x=>x*-2)', Choice.KEEP),
        ]
        for stages, expected in cases:
            p = pushdown(plan(stages))
            self.assertEqual(count_decision(p, analyze_bounds(p))[0], expected, stages)
        raw = plan('.map(x=>x*2).filter(x=>x==4)')
        self.assertEqual(count_decision(raw, analyze_bounds(raw))[0], Choice.KEEP)

    def test_real_backends_and_diagnostics(self):
        p = parse((ROOT/'examples/inverse.ax').read_text())
        with patch.object(_count_policy, 'main', wraps=_count_policy.main) as rule:
            self.assertIn('data.count(0)', lower(p, 'auto'))
            self.assertIn('total += (x == (0LL))', kernel(p))
            self.assertEqual(rule.call_count, 2)
            lower(p, 'staged')
            self.assertEqual(rule.call_count, 2)
        out = subprocess.check_output([sys.executable, 'axiom.py', 'check', 'examples/inverse.ax', '--ir'],
                                      cwd=ROOT, text=True)
        self.assertIn('count_policy.ax: count_value [single_input, filtered]', out)
