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
from src.native import build_native, emit_c
from src.segments import combine_sums

ROOT = Path(__file__).resolve().parents[1]
FEE = parse((ROOT/'examples/squared_fee.ax').read_text())
RECONCILE = parse((ROOT/'examples/reconcile.ax').read_text())
LO, HI = -2**31, 2**31-1


def program(body):
    return parse('fn f(a:[i32]){' + body + '}')


class IdentityTests(unittest.TestCase):
    def test_no_scan(self):
        self.assertIn('return 25 * len(data) ** 2', lower(FEE, 'auto'))
        self.assertEqual(lower(RECONCILE, 'auto').splitlines()[-1], '    return 0')
        for p in (FEE, RECONCILE):
            for xs in [[], [LO, HI], [-1,0,1,5,6,6], [HI]*100]:
                self.assertEqual(compile_fn(p, 'auto')(xs), compile_fn(p, 'staged')(xs))

    def test_false_identity_at_boundary(self):
        source = (ROOT/'examples/reconcile.ax').read_text().replace('x >= 6', 'x >= 7')
        p = parse(source)
        self.assertIsNone(combine_sums(p))
        self.assertEqual(compile_fn(p, 'auto')([6]), -144)

    def test_linear_residual_and_bias(self):
        p = program('let s=a.sum(); (s+3)*(s+3)-s*s')
        self.assertIn('return sum(data) * 6 + 9', lower(p, 'auto'))
        self.assertEqual(compile_fn(p, 'auto')([]), 9)
        self.assertEqual(compile_fn(p, 'auto')([HI, HI]), 12*HI+9)

    def test_random_holes(self):
        rng = random.Random(29)
        for _ in range(60):
            k, b = rng.randint(-9,9), rng.randint(-6,6)
            p = program(f'''let s=a.map(x=>x*2+{b}).sum()
                let l=a.filter(x=>x!={k}).map(x=>x*2+{b}).sum()
                let r=a.filter(x=>x=={k}).map(x=>x*2+{b}).sum()
                s*s-l*l-2*l*r-r*r + 3*l-7''')
            self.assertIsNotNone(combine_sums(p))
            xs = [LO, HI, k, k+1, k-1, k] + [rng.randint(-99,99) for _ in range(50)]
            self.assertEqual(compile_fn(p, 'auto')(xs), compile_fn(p, 'staged')(xs))

    def test_expansion_limits_and_effects(self):
        p = program('let s=a.sum(); s*s*s*s*s - s*s*s*s*s')
        self.assertIsNone(combine_sums(p))
        self.assertEqual(compile_fn(p, 'auto')([HI]), 0)
        p = parse('fn f(a:[i32]) !io { let s=a.trace().sum(); s*s - s*s }')
        self.assertIsNone(combine_sums(p))
        self.assertIn('print(', lower(p, 'auto'))
        with self.assertRaises(ValueError):
            emit_c(p)

    @unittest.skipUnless(shutil.which('cc'), 'requires cc')
    def test_native_wide_horner(self):
        prefix = 'let n=a.map(x=>1).sum(); '
        expr = '2147483647*n*n*n*n-47*n*n+8*n-5'
        plans = [FEE, RECONCILE, program(prefix+expr), program(prefix+'0-('+expr+')'),
                 program(prefix+'n*n*n*n-100000*n*n*n+1')]
        rows = [[], [LO], [HI, LO], [5]*1000, [7]*100000]
        raw = ''.join(json.dumps(xs)+'\n' for xs in rows)
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            for i, p in enumerate(plans):
                exe = Path(folder)/str(i)
                build_native(emit_c(p), exe)
                got = subprocess.check_output([exe, '--stream'], input=raw, text=True)
                ref = compile_fn(p, 'staged')
                self.assertEqual(got.splitlines(), [str(ref(xs)) for xs in rows])
                proc = subprocess.run([exe], input='[1,2,2147483648]', capture_output=True, text=True)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout, '')
