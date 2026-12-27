import ast
from pathlib import Path
import random
import subprocess
import sys
import unittest

from axiom import compile_fn, emit, parse
from src.frontend import explain, parse_ir

ROOT = Path(__file__).resolve().parents[1]


def plan(body):
    return parse('fn f(n: i32) { ' + body + ' }')


class RangeTests(unittest.TestCase):
    def test_billion_and_i32_boundaries(self):
        source = (ROOT/'examples/triangular.ax').read_text()
        fn = compile_fn(parse(source), 'auto')
        for n, result in [(-2**31, 0), (-1, 0), (0, 0), (1, 1), (10, 55),
                          (10**9, 500000000500000000),
                          (2**31-1, 2305843008139952128)]:
            self.assertEqual(fn(n), result)

    def test_signed_bounds(self):
        for lo in range(-6, 7):
            for hi in range(-6, 7):
                graph = plan(f'range({lo}, {hi}).sum()')
                self.assertEqual(compile_fn(graph, 'auto')(0), sum(range(lo, hi)))
        fn = compile_fn(plan('let arg=n; range(arg-4, n + 3).sum()'), 'auto')
        for n in (-2**31, 0, 2**31-1):
            self.assertEqual(fn(n), sum(range(n-4, n+3)))

    def test_affine_random(self):
        rng = random.Random(9)
        for _ in range(80):
            lo, k, m, b = (rng.randint(-15, 15) for _ in range(4))
            graph = plan(f'range({lo}, n).map(x=>x+{k}).map(t=>t*{m}).map(y=>y-{b}).sum()')
            a, s = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
            for n in (-12, -1, 0, 12, 25):
                expected = sum((x+k)*m-b for x in range(lo, n))
                self.assertEqual(a(n), expected)
                self.assertEqual(s(n), expected)

    def test_shared_no_loops(self):
        graph = parse_ir((ROOT/'examples/range_shared.ax').read_text())
        self.assertIn('range(', graph.describe())
        self.assertIn('closed-form', explain(graph, 'auto'))
        code = emit(graph, 'auto', 1024)
        fn = next(n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef))
        self.assertFalse(any(isinstance(n, (ast.For, ast.While, ast.comprehension))
                             for n in ast.walk(fn)))
        self.assertIn('5 * s1', code)
        self.assertEqual(compile_fn(graph, 'auto')(10**9), 2500000002500000000)

    def test_independent_ranges(self):
        graph = plan('''let xs = range(n, 8)
                        let a = xs.map(x=>x+2).sum()
                        let b = xs.map(x=>x*3).sum()
                        let c = a - b
                        let d = range(-4,n).sum()
                        c*d''')
        for n in range(-10, 12):
            expected = sum(2-2*x for x in range(n,8))*sum(range(-4,n))
            self.assertEqual(compile_fn(graph, 'auto')(n), expected)

    def test_reject_invalid_ranges(self):
        for expr in ['range(0,missing).sum()', 'range(0,n,2).sum()', 'range(1,2)',
                     'range(0,n).filter(x=>x>0).sum()', 'range(0,n).sort().take(1)',
                     'range(0,2147483648).sum()', 'let xs=range(0,n);range(0,xs).sum()']:
            with self.assertRaises(ValueError, msg=expr):
                plan(expr)
        with self.assertRaises(ValueError):
            parse('fn f(n:i32) !io {range(1,n).trace().sum()}')
        with self.assertRaises(ValueError):
            parse('fn f(n:[i32]) {range(1,n).sum()}')

    def test_run_and_standalone(self):
        cmd = [sys.executable, 'axiom.py']
        source = subprocess.check_output(cmd+['build','examples/triangular.ax'], text=True, cwd=ROOT)
        for run in (cmd+['run','examples/triangular.ax'], [sys.executable,'-I','-c',source]):
            for invalid in ['true', '[]', '1.5', '2147483648', '-2147483649']:
                result = subprocess.run(run+['--stream'], cwd=ROOT, text=True,
                                        input='10\n-1\n'+invalid+'\n', capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '55\n0\n')
                self.assertIn('record 3', result.stderr)
