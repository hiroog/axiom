import ast
import json
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

from axiom import compile_fn
from src.frontend import parse
from src.fusion import lower
from src.native import build_native, emit_c, kernel
from src.segments import combine_sums

ROOT = Path(__file__).resolve().parents[1]
BALANCE = parse((ROOT / 'examples/balance.ax').read_text())
SPLIT = parse((ROOT / 'examples/split.ax').read_text())
LO, HI = -2**31, 2**31-1


def program(body):
    return parse('fn f(a:[i32]){' + body + '}')


class SegmentTests(unittest.TestCase):
    def test_cancel_and_reunite(self):
        self.assertIn('return len(data) * 5', lower(BALANCE, 'auto'))
        self.assertNotIn('data[i]', kernel(BALANCE))
        self.assertIn('return sum(data) * 2', lower(SPLIT, 'auto'))
        self.assertNotIn('if (!(x', kernel(SPLIT))
        p = program('a.filter(x=>x!=0).sum() + 0')
        self.assertIn('return sum(data)', lower(p, 'auto'))

    def test_bias_and_shared_operands(self):
        p = program('let s=a.map(x=>2*x+1).sum(); let t=s+s; (2+1)*s-t-s+9')
        self.assertEqual(lower(p, 'auto'), 'def main(data):\n    return 9')
        self.assertEqual(compile_fn(p, 'auto')([]), 9)
        self.assertIn('ax_coeffs[] = {(9LL)}', emit_c(p))

    def test_overlaps_holes_and_endpoints(self):
        p = program('''let a1=a.filter(x=>x!=-1).map(x=>-3*x+2).sum()
            let a2=a.filter(x=>x<=3).map(x=>7*x-2).sum()
            let a3=a.filter(x=>x==-2147483648).sum()
            let a4=a.filter(x=>x==2147483647).sum()
            2*a1 - (a2+a3) + a4 + 3''')
        code = lower(p, 'auto')
        self.assertEqual(sum(isinstance(n, ast.For) for n in ast.walk(ast.parse(code))), 1)
        self.assertIsNotNone(combine_sums(p))
        fast, reference = [compile_fn(p, mode) for mode in ('auto', 'staged')]
        for x in [LO, LO+1, HI-1, HI, *range(-8, 9)]:
            self.assertEqual(fast([x]), reference([x]))

    def test_fallback(self):
        for p in (program('a.sum()*a.sum()'), program('let s=a.sum(); if s<1 {2} else {4}'),
                  program('a' + ''.join(f'.filter(x=>x!={2*i})' for i in range(15))
                          + '.sum() + 1')):
            self.assertIsNone(combine_sums(p))
            for data in [[], [1,2,3], [LO,HI]]:
                self.assertEqual(compile_fn(p, 'auto')(data), compile_fn(p, 'staged')(data))

    def test_randomized(self):
        rng = random.Random(27)
        xs = [LO, LO+1, HI-1, HI, *range(-12, 13)]
        for _ in range(100):
            lines = []
            for j in range(3):
                term = 'a'
                for _ in range(4):
                    k = rng.randrange(-5, 6)
                    if rng.randrange(2):
                        term += f'.map(t=>{k}*t+{rng.randrange(-3,4)})'
                    else:
                        op = rng.choice(['<','>','<=','>=','==','!='])
                        term += f'.filter(t=>t{op}{k})'
                lines.append(f'let s{j}={term}.sum()')
            p = program(';'.join(lines+['(s0+s1)*(-3)-s2+2*s0+7']))
            fast, ref = compile_fn(p, 'auto'), compile_fn(p, 'staged')
            for row in ([], xs, *([x] for x in xs)):
                self.assertEqual(fast(row), ref(row), lines)

    @unittest.skipUnless(shutil.which('cc'), 'requires cc')
    def test_native_and_wide(self):
        p = program('a.filter(x=>x<0).map(x=>x*-2147483648).sum() + '
                    'a.filter(x=>x>=0).map(x=>x*-2147483648).sum()')
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            for i, plan in enumerate((p, BALANCE, SPLIT)):
                exe = Path(folder)/str(i)
                build_native(emit_c(plan), exe)
                ref = compile_fn(plan, 'staged')
                for data in ([], [LO, LO, LO], [-3,5,6,HI]):
                    output = subprocess.check_output([exe], input=json.dumps(data), text=True)
                    self.assertEqual(int(output), ref(data))
