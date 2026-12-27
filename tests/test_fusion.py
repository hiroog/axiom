import ast
import operator
from pathlib import Path
import random
import subprocess
import sys
import unittest

from axiom import compile_fn, emit, parse

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = (ROOT / 'examples/positive.ax').read_text(encoding='utf-8')


def reduction(stages):
    return parse('fn total(a: [i32]) -> int { a' + stages + '.sum() }')


class FusionTests(unittest.TestCase):
    def test_boundaries(self):
        plan = parse(EXAMPLE)
        for mode in ('auto', 'fused', 'staged'):
            fn = compile_fn(plan, mode)
            for xs in [[], [0, -1], [3, 3, -1, 0], [-2**31, 2**31-1]*4]:
                original = xs.copy()
                self.assertEqual(fn(xs), sum(2*x for x in xs if x > 0))
                self.assertEqual(xs, original)
        self.assertEqual(compile_fn(reduction(''), 'auto')([-4, 1]), -3)
        big = reduction('.map(v => v * 2147483647)' * 3)
        self.assertEqual(compile_fn(big, 'auto')([2]), 2 * (2**31-1)**3)

    def test_order(self):
        plan = reduction('.map(x=>x * -2).filter(y=>y>=0).map(z=>z+1).filter(t=>t!=1)')
        self.assertEqual(compile_fn(plan, 'auto')([-3, 0, 5, -1]), 10)

    def test_random_programs(self):
        rng = random.Random(731)
        ops = {'map': {'+': operator.add, '-': operator.sub, '*': operator.mul},
               'filter': {'>': operator.gt, '<': operator.lt, '==': operator.eq,
                          '>=': operator.ge, '<=': operator.le, '!=': operator.ne}}
        for _ in range(100):
            xs = [rng.randint(-50, 50) for _ in range(rng.randrange(100))]
            expected = xs.copy()
            stages = ''
            for _ in range(rng.randrange(1, 8)):
                kind = rng.choice(list(ops))
                op = rng.choice(list(ops[kind]))
                value = rng.randint(-5, 5)
                stages += f'.{kind}(item => item {op} {value})'
                fn = ops[kind][op]
                if kind == 'map':
                    expected = [fn(x, value) for x in expected]
                else:
                    expected = [x for x in expected if fn(x, value)]
            for mode in ('staged', 'fused'):
                self.assertEqual(compile_fn(reduction(stages), mode)(xs), sum(expected))

    def test_generated_kernel(self):
        tree = ast.parse(emit(parse(EXAMPLE), 'auto', 1024))
        main = next(node for node in tree.body if isinstance(node, ast.FunctionDef))
        nodes = list(ast.walk(main))
        self.assertEqual(main.name, 'main')
        self.assertEqual(sum(isinstance(n, ast.For) for n in nodes), 1)
        self.assertFalse(any(isinstance(n, (ast.ListComp, ast.List, ast.Call)) for n in nodes))

    def test_reject_invalid_input(self):
        for bad in ['.map(x=>y+1)', '.filter(t=>t*2)', '.map(x=>x<3)',
                    '.map(x=>x+2147483648)', '.map(x=>print(x))',
                    '.sum()', '.map(x=>x/2)', '.map(x=>x+1);print(2)']:
            with self.assertRaises(ValueError, msg=bad):
                reduction(bad)
        for src in [EXAMPLE.replace('-> int', '-> i32'), EXAMPLE.replace('.sum()', ''),
                    EXAMPLE.replace('data\n', 'other\n')]:
            with self.assertRaises(ValueError):
                parse(src)
        for mode in ('sort', 'heap', 'learn'):
            with self.assertRaises(ValueError):
                compile_fn(parse(EXAMPLE), mode)
        with self.assertRaises(ValueError):
            compile_fn(10, 'fused')

    def test_independent_program(self):
        code = subprocess.check_output([sys.executable, 'axiom.py', 'build', 'examples/positive.ax'],
                                       cwd=ROOT, text=True)
        result = subprocess.run([sys.executable, '-I', '-c', code, '--stream'],
                                text=True, input='[-2, 0, 3, 4]\n[]\n[2147483648]\n',
                                capture_output=True)
        self.assertEqual(result.stdout, '14\n0\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('record 3', result.stderr)
