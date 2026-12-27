import ast
from contextlib import redirect_stderr
import io
from pathlib import Path
import random
import subprocess
import sys
import unittest

from axiom import compile_fn, emit, parse
from src.frontend import parse_ir
from src.native import emit_c

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding='utf-8')


def program(body, effects=''):
    return parse('fn f(a:[i32]) ' + effects + ' { ' + body + ' }')


class BindingsTests(unittest.TestCase):
    def test_same_backend_code(self):
        named = parse(read('examples/bindings.ax'))
        direct = parse(read('examples/positive.ax'))
        self.assertEqual(named, direct)
        self.assertEqual(emit(named, 'auto', 1024), emit(direct, 'auto', 1024))
        for mode in ('auto', 'learn'):
            self.assertEqual(emit_c(named, mode, parallel=True),
                             emit_c(direct, mode, parallel=True))

    def test_binding_syntax(self):
        source = 'let xs = a; let n = xs\n.filter(x=>x>0)\n.sum(); let s=n; s'
        self.assertEqual(compile_fn(program(source), 'auto')([1, 2, -4]), 3)
        self.assertEqual(program('let xs=a; let k=xs.sort().take(3); k'), 3)
        self.assertEqual(compile_fn(program('let total=a.sum();total * total'),
                                    'auto')([3, 4]), 49)

    def test_bad_names_types_and_statements(self):
        for body in ['let a=a.sum();a', 'let x=y; let y=a.sum(); x',
                     'let x=x.sum();x', 'let x=a;let x=a;x.sum()',
                     'let n=a.sum(); n.map(x=>x+1).sum()', 'let b=a;b + b',
                     'let n=a.sum() n', 'let n=a.sum();', 'let n=a.sum();n; n',
                     'let bad=a.map(x=>x>1);a.sum()', 'let bad=a.trace();a.sum()',
                     'let b=a;b', 'let b=a;unknown.sum()', 'let n=a.sum(); n + unknown']:
            with self.assertRaises(ValueError, msg=body):
                program(body)

    def test_dead_code_and_ir(self):
        raw = parse_ir('fn f(a:[i32]){let unused=a.map(x=>x+7);let total=a.sum();total}')
        self.assertIn('[dead]', raw.describe())
        self.assertEqual(raw.optimize(), program('a.sum()'))
        r = subprocess.run([sys.executable, 'axiom.py', 'check', 'examples/bindings.ax', '--ir'],
                           cwd=ROOT, text=True, capture_output=True, check=True)
        self.assertIn('map(%1, x * 2) : [int]  # doubled', r.stdout)
        self.assertIn('strategy: fused', r.stdout)

    def test_shared_computation_once(self):
        plan = parse(read('examples/shared.ax'))
        tree = ast.parse(emit(plan, 'auto', 1024))
        main = next(item for item in tree.body if isinstance(item, ast.FunctionDef))
        nodes = list(ast.walk(main))
        self.assertEqual(sum(isinstance(node, ast.For) for node in nodes), 1)
        self.assertEqual(sum(isinstance(node, ast.Compare) for node in nodes), 1)
        self.assertFalse(any(isinstance(node, ast.ListComp) for node in nodes))
        self.assertEqual(compile_fn(plan, 'auto')([-1, 2, 3]), 15)

    def test_independent_filters(self):
        plan = program('''let p=a.filter(x=>x>0)
            let t=p.map(x=>x*3)
            let left=t.filter(x=>x<20).map(x=>x+1).sum()
            let right=t.filter(x=>x>=20).sum()
            let all=a.sum()
            let delta=left - right
            delta + all''')
        rng = random.Random(9)
        funcs = [compile_fn(plan, mode) for mode in ('staged', 'auto', 'fused')]
        for n in range(100):
            xs = [rng.randrange(-10, 11) for _ in range(n)]
            expected = sum(xs) + sum(3*x+1 if 3*x < 20 else -3*x for x in xs if x > 0)
            for fn in funcs:
                self.assertEqual(fn(xs), expected)

    def test_effects_preserved_and_not_duplicated(self):
        plan = program('''let logged=a.trace()
            let unused=logged.map(x=>x*3).trace()
            let s=logged.sum()
            let t=logged.map(x=>x+1).sum()
            s+t''', '!io')
        self.assertEqual(plan.strategy('auto'), 'staged')
        with self.assertRaises(ValueError):
            compile_fn(plan, 'fused')
        output = io.StringIO()
        with redirect_stderr(output):
            self.assertEqual(compile_fn(plan, 'auto')([1, 2]), 8)
        self.assertEqual(output.getvalue(), '1\n2\n3\n6\n')

    def test_selection_boundary(self):
        plan = program('let picked=a.sort().take(2);picked.sum()')
        self.assertEqual(compile_fn(plan, 'auto')([3, 0, 1]), 1)
        with self.assertRaises(ValueError):
            emit_c(plan)

    def test_multiply_after_reduction(self):
        plan = parse(read('examples/shared.ax'))
        tree = ast.parse(emit(plan, 'auto', 1024))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef))
        loop = next(n for n in main.body if isinstance(n, ast.For))
        self.assertFalse(any(isinstance(n, ast.Mult) for n in ast.walk(loop)))
        self.assertTrue(any(isinstance(n, ast.Mult) for n in ast.walk(main)))

    def test_chained_sums_and_another_use(self):
        plan = program('''let p=a.filter(x=>x>=0)
            let b=p.map(x=>x * -3)
            let c=b.map(x=>x * 4)
            let last=c.sum()
            let mid=b.sum()
            let first=p.sum()
            let other=b.filter(x=>x< -4).sum()
            let tmp=first-mid
            let pair=tmp+last
            pair+other''')
        for xs in [[], [0], [-1, 1, 2, 10, 2147483647]]:
            expected = -8*sum(x for x in xs if x>=0) - 3*sum(x for x in xs if x>=2)
            for mode in ('auto', 'staged'):
                self.assertEqual(compile_fn(plan, mode)(xs), expected)

    def test_random_graphs(self):
        rng = random.Random(2026)
        xs = [-2**31, 2**31-1, 0] + list(range(-20, 21))
        for _ in range(100):
            arrays = {'a': xs}
            lines = []
            for i in range(6):
                src = rng.choice(list(arrays))
                label = f'b{i}'
                k = rng.randint(-5, 5)
                if rng.randrange(3):
                    op = f'map(x=>x*{k})'
                    arrays[label] = [x*k for x in arrays[src]]
                else:
                    op = f'filter(x=>x>{k})'
                    arrays[label] = [x for x in arrays[src] if x > k]
                lines.append(f'let {label}={src}.{op}')
            chosen = rng.choices(list(arrays), k=5)
            for i, name in enumerate(chosen):
                lines.append(f'let sum{i}={name}.sum()')
            lines.append('let total0=sum0')
            for i in range(1, len(chosen)):
                lines.append(f'let total{i}=total{i-1}+sum{i}')
            plan = program(';'.join(lines+['total4']))
            expected = sum(sum(arrays[name]) for name in chosen)
            for mode in ('auto', 'staged'):
                self.assertEqual(compile_fn(plan, mode)(xs), expected)
