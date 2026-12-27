import ast
from contextlib import redirect_stderr
from io import StringIO
from itertools import product
import operator
from pathlib import Path
import subprocess
import sys
import unittest

from axiom import compile_fn, discover_plan, emit, parse
from src.frontend import parse_ir

ROOT = Path(__file__).resolve().parents[1]
LOW, HIGH = -(2**31), 2**31-1
COMPARE = {'>': operator.gt, '>=': operator.ge, '<': operator.lt,
           '<=': operator.le, '==': operator.eq, '!=': operator.ne}


def scalar(body):
    return parse('fn f(n:i32)->int{' + body + '}')


def comparisons(graph, mode='auto'):
    code = ast.parse(emit(graph, mode, 1024))
    body = next(n for n in code.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
    return sum(isinstance(n, ast.Compare) for n in ast.walk(body))


class ConditionTests(unittest.TestCase):
    def test_remove_impossible_branch(self):
        g = parse((ROOT/'examples/conditions.ax').read_text())
        self.assertEqual(comparisons(g, 'staged'), 2)
        self.assertEqual(comparisons(g), 1)
        self.assertIn('optimized:', g.describe())
        for mode in ('auto', 'staged', 'discover'):
            fn = compile_fn(g, mode)
            for n in (LOW, -1, 0, 1, HIGH):
                self.assertEqual(fn(n), max(n, 0)**2)

    def test_all_combinations(self):
        for op, other in product(COMPARE, repeat=2):
            for k in (-1, 0, 1):
                body = (f'if n {op} 0 {{ if n {other} {k} {{ 5 }} else {{ 6 }} }} '
                        f'else {{ if n {other} {k} {{ 7 }} else {{ 8 }} }}')
                g = scalar(body)
                for mode in ('auto', 'staged', 'discover'):
                    fn = compile_fn(g, mode)
                    for n in (LOW, -2, -1, 0, 1, 2, HIGH):
                        expected = (5 if COMPARE[op](n, 0) else 7) + int(not COMPARE[other](n, k))
                        self.assertEqual(fn(n), expected, (body, mode, n))

    def test_bounds_equality_and_holes(self):
        for expr in ('if n >= -2147483648 { n } else { 0 }',
                     'if n > 2147483647 { 0 } else { n }',
                     'if n != 3 { n } else { n }'):
            self.assertEqual(comparisons(scalar(expr)), 0)
        g = scalar('if n != 2 { if n == 2 { 1 } else { 3 } } else { 4 }')
        self.assertEqual(comparisons(g), 1)
        g = scalar('if n == -2147483648 { 11 } else { if n != 2147483647 { 9 } else { 4 } }')
        self.assertEqual(len(discover_plan(g).pieces), 3)
        fn = compile_fn(g, 'discover')
        self.assertEqual([fn(x) for x in [LOW, LOW+1, 0, HIGH-1, HIGH]], [11,9,9,9,4])

    def test_discovery_merges_equivalent_neighbors(self):
        g = scalar('if n>0 {if n< -10 {99} else {n*n}} else {0}')
        self.assertEqual(len(discover_plan(g).pieces), 3)
        self.assertEqual(comparisons(g, 'discover'), 1)
        self.assertEqual(comparisons(scalar('if n<0 {n+n} else {2*n}'), 'discover'), 0)

    def test_helper_on_wide_sum(self):
        g = parse('''fn main(a:[i32]){let s=a.sum(); cap(s)}
                     fn cap(x:int)->int{if x>2147483647 { 1 } else { 0 }}''')
        for mode in ('auto', 'staged', 'fused'):
            fn = compile_fn(g, mode)
            self.assertEqual(fn([HIGH, HIGH]), 1)
            self.assertEqual(fn([HIGH]), 0)

    def test_separate_variables_and_aliases(self):
        g = parse('''fn f(a:[i32]){
            let s=a.sum()
            let p=a.filter(x=>x>0).sum()
            let alias=s
            if s<0 {if alias>=0 { 9 } else { if p>0 { 2 } else { 1 } }} else { 0 }
        }''')
        self.assertEqual(g.describe().count('optimized:'), 1)
        fn = compile_fn(g, 'auto')
        self.assertEqual([fn(a) for a in ([], [-1], [-5,3], [1])], [0,1,2,0])

    def test_range_sum_and_conditional_binding(self):
        g = scalar('''let s=range(1,n+1).sum()
            let a=if n>1 { s + n } else { n * n }
            a+s''')
        for mode in ('staged', 'auto', 'discover'):
            fn = compile_fn(g, mode)
            for n in range(-8, 10):
                s = sum(range(1,n+1))
                self.assertEqual(fn(n), s + (s+n if n>1 else n*n))

    def test_computed_guard_uses_safe_fallback(self):
        g = scalar('let s=range(1,n+1).sum(); if s>5 { s } else { 0 }')
        self.assertIn('computed value', discover_plan(g).fallback)
        fn = compile_fn(g, 'discover')
        self.assertEqual((fn(2), fn(3)), (0, 6))

    def test_trace_not_removed(self):
        graph = parse('fn f(a:[i32]) !io { let s=a.trace().sum(); if s>0 { 1 } else { 1 }}')
        trace = StringIO()
        with redirect_stderr(trace):
            self.assertEqual(compile_fn(graph, 'auto')([5, -1]), 1)
        self.assertEqual(trace.getvalue(), '5\n-1\n')

    def test_invalid_even_in_dead_branches(self):
        for body in ('if n>0 { 1 }', 'if n>0 {1} else {}',
                     'if n>2147483647 { missing } else { 1 }',
                     'if n>2147483648 { 0 } else { 1 }',
                     'if n!=0 { 1 } else { -2147483649 }',
                     'if n>=0 { 4 } else { trace(n) }',
                     'if n==0 { 1 } else { 2 } }',
                     'if n>0 {'*50 + '1' + '} else { 0 }'*50):
            with self.subTest(body=body), self.assertRaises(ValueError):
                scalar(body)
        for src in ('fn f(a:[i32]){if a>0 {0} else {1}}',
                    'fn f(a:[i32]){let n=a.sum(); if n>0 {a} else {n}}'):
            with self.assertRaisesRegex(ValueError, 'integer'):
                parse_ir(src)

    def test_else_if_and_late_threshold(self):
        g = scalar('if n < 0 { -1 } else if n == 0 { 0 } else if n <= 0 { 99 } else { 1 }')
        self.assertEqual(comparisons(g), 2)
        for mode in ('auto', 'staged', 'discover'):
            fn = compile_fn(g, mode)
            self.assertEqual([fn(x) for x in (-5, 0, 5)], [-1, 0, 1])

    def test_cli(self):
        args = [sys.executable, 'axiom.py', 'run', 'examples/conditions.ax', '--stream']
        out = subprocess.check_output(args, cwd=ROOT, text=True, input='-3\n0\n4\n')
        self.assertEqual(out, '0\n0\n16\n')
