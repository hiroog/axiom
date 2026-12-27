import ast
from fractions import Fraction
from pathlib import Path
import random
import subprocess
import sys
import unittest

from axiom import compile_fn, discover_plan, emit, parse
from src.discovery import discover, infer, verify, MIN_INPUT, STOP

ROOT = Path(__file__).resolve().parents[1]


def example(name):
    return parse((ROOT/name).read_text())


def program(body):
    return parse('fn demo(n:i32){'+body+'}')


class DiscoveryTests(unittest.TestCase):
    def test_difference_pattern(self):
        self.assertEqual(infer(1, [3, 8, 15, 24, 35]), (0, 2, 1))
        self.assertEqual(infer(-2, [1, 0, 0, 1, 3]), (0, Fraction(1,2), Fraction(1,2)))
        result = discover_plan(example('examples/pattern.ax'))
        self.assertEqual([(p.lo, p.stop) for p in result.pieces], [(MIN_INPUT,1),(1,STOP)])
        self.assertEqual(result.pieces[0].coeffs, (0,))
        self.assertEqual(result.pieces[1].coeffs, (0, 2, 1))

    def test_false_prefix(self):
        graph = example('examples/misleading.ax')
        piece, = discover_plan(graph).pieces
        self.assertEqual(piece.counterexample, (6, 0, 120))
        self.assertEqual(piece.proof, 'identity')
        fn = compile_fn(graph, 'discover')
        for n in [-10, 0, 1, 5, 6, 100]:
            self.assertEqual(fn(n), (n-1)*(n-2)*(n-3)*(n-4)*(n-5))

    def test_bad_observations_not_emitted(self):
        result = discover(example('examples/pattern.ax'), lambda n: 42)
        self.assertFalse(result.pieces)
        self.assertIn('counterexample', result.fallback)
        with self.assertRaises(ValueError):
            result.emit()

    def test_short_domains(self):
        self.assertEqual(verify((0,), (0, -1, 1), 0, 2), (True,'exhaustive'))
        self.assertEqual(verify((0,), (0, -1, 1), 0, 3), (False,2))
        graph = program('range(2147483646,n).sum()')
        last = discover_plan(graph).pieces[-1]
        self.assertEqual(last.proof, 'exhaustive')
        self.assertEqual(compile_fn(graph, 'discover')(STOP-1), 2147483646)

    def test_cancellation_and_code(self):
        graph = example('examples/cancellation.ax')
        fn = compile_fn(graph, 'discover')
        for n in (MIN_INPUT, -1, 0, 1, 12, 10**9, STOP-1):
            self.assertEqual(fn(n), max(n, 0)**2)
        tree = ast.parse(emit(graph, 'discover', 1024))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef))
        self.assertFalse(any(isinstance(n, (ast.For, ast.While, ast.Call, ast.Div, ast.FloorDiv))
                             for n in ast.walk(main)))

    def test_multiple_piece_boundaries(self):
        rng = random.Random(120)
        for _ in range(40):
            l, r, offset = [rng.randint(-8,8) for _ in range(3)]
            graph = program(f'''let a=range({l},n+1).map(x=>x*x+{offset}).sum()
                    let b=range(n,{r}).map(x=>x*3).sum()
                    let c=a*b
                    c+a''')
            fn = compile_fn(graph, 'discover')
            for n in range(-12, 13):
                a = sum(x*x+offset for x in range(l, n+1))
                b = sum(3*x for x in range(n,r))
                self.assertEqual(fn(n), a*b+a)

    def test_high_degree_fallback(self):
        graph = program('range(0,n).map(x=>' + '*'.join(['x']*32) + ').sum()')
        result = discover_plan(graph)
        self.assertFalse(result.pieces)
        self.assertIn('degree', result.fallback)
        self.assertEqual(compile_fn(graph, 'discover')(9), sum(x**32 for x in range(9)))

    def test_cli(self):
        cmd = [sys.executable, 'axiom.py']
        r = subprocess.run(cmd+['check','examples/misleading.ax','--mode','discover'],
                           text=True, capture_output=True, check=True, cwd=ROOT)
        self.assertIn('0 != 120', r.stdout)
        r = subprocess.run(cmd+['build','examples/trace.ax','--mode','discover'],
                           text=True, capture_output=True, cwd=ROOT)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, '')
        code = subprocess.check_output(cmd+['build','examples/squares.ax','--mode','discover'],
                                       cwd=ROOT, text=True)
        result = subprocess.check_output([sys.executable, '-I', '-c', code, '--stream'],
                                         text=True, input='-1\n10\n1000000000\n')
        self.assertEqual(result, '0\n385\n333333333833333333500000000\n')
