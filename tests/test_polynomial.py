import ast
from pathlib import Path
import random
import subprocess
import sys
import unittest

from axiom import compile_fn, emit, parse
from src.polynomial import antidifference
from src.ranges import explain_range

ROOT = Path(__file__).resolve().parents[1]


def plan(expr, bounds='1, n+1'):
    return parse(f'fn f(n:i32){{range({bounds}).map(x=>{expr}).sum()}}')


class PolynomialTests(unittest.TestCase):
    def test_squares(self):
        graph = plan('x*x')
        fn = compile_fn(graph, 'auto')
        for n in (-2**31, -1, 0, 1, 10, 10**9, 2**31-1):
            expected = n*(n+1)*(2*n+1)//6 if n > 0 else 0
            self.assertEqual(fn(n), expected)
        self.assertIn('2*input^3 + 3*input^2 + input', explain_range(graph)[0])
        tree = ast.parse(emit(graph, 'auto', 1024))
        main = next(node for node in tree.body if isinstance(node, ast.FunctionDef))
        self.assertFalse(any(isinstance(node, (ast.For, ast.While, ast.comprehension))
                             for node in ast.walk(main)))

    def test_all_degrees_signed(self):
        for degree in range(33):
            expr = '*'.join(['x']*degree) or '1'
            graph = plan(expr, '-7,n')
            f = compile_fn(graph, 'auto')
            for n in (-10, -7, -6, -1, 0, 1, 9, 16):
                self.assertEqual(f(n), sum(x**degree for x in range(-7, n)))

    def test_random_polynomials(self):
        rng = random.Random(11)
        for _ in range(100):
            coeffs = [rng.randint(-9, 9) for _ in range(rng.randint(3, 10))]
            expr = ' + '.join(str(c)+'*x'*k for k, c in enumerate(coeffs))
            graph = plan(expr, '-3,n+2')
            a, b = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
            for n in (-10, -4, 0, 1, 10):
                expected = sum(c*x**k for x in range(-3, n+2)
                               for k, c in enumerate(coeffs))
                self.assertEqual(a(n), expected)
                self.assertEqual(b(n), expected)

    def test_shifted_ranges_and_composition(self):
        graph = parse('''fn f(n:i32) {
            let xs=range(n-2,n+4)
            let a=xs.map(y=>(y+1)*(y-2)).map(t=>t*t+1).sum()
            let b=xs.map(x=>-x*x + 3*x - 5).sum()
            a-b
        }''')
        for n in (-2**31, -5, 4, 2**31-1):
            expected = sum(((x+1)*(x-2))**2+1+x*x-3*x+5 for x in range(n-2, n+4))
            for mode in ('auto', 'staged'):
                self.assertEqual(compile_fn(graph, mode)(n), expected)

    def test_distinct_ranges(self):
        graph = parse('''fn f(n:i32) {
            let a=range(-2, 3).map(x=>x*x).sum()
            let b=range(n, 3).map(x=>x*x*x).sum()
            let c=a*b
            c+a
        }''')
        for n in (-4, 2, 3, 6):
            self.assertEqual(compile_fn(graph, 'auto')(n), 10*sum(x**3 for x in range(n,3))+10)

    def test_exact_coefficients(self):
        self.assertEqual(antidifference((0, 0, 1)), ((0, 1, -3, 2), 6))
        self.assertEqual(compile_fn(plan('x*x-x*x+7'), 'auto')(5), 35)
        self.assertEqual(compile_fn(plan('-(x + 3)*-2'), 'staged')(5), 60)
        self.assertEqual(compile_fn(plan('-2147483648 * x*x'), 'auto')(1), -2147483648)

    def test_reject_invalid(self):
        for bad in ['x/2', 'x//2', 'x**2', 'x^2', 'x%2', 'x<n', 'x+y', 'f(x)',
                    'x.__class__', 'x +', '()', 'x x', '2147483648', 'x*'*32+'x',
                    '('*66+'x'+')'*66]:
            with self.assertRaises(ValueError, msg=bad):
                plan(bad)
        graph = parse('fn f(n:i32){range(1,n)' + '.map(x=>x*x)'*6 + '.sum()}')
        with self.assertRaisesRegex(ValueError, 'degree'):
            compile_fn(graph, 'auto')

    def test_standalone(self):
        code = subprocess.check_output([sys.executable, 'axiom.py', 'build', 'examples/polynomial.ax'],
                                       cwd=ROOT, text=True)
        result = subprocess.check_output([sys.executable, '-I', '-c', code, '--stream'],
                                         input='-1\n0\n10\n', text=True)
        self.assertEqual(result, '0\n0\n1315\n')
