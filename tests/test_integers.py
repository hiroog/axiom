import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from axiom import compile_fn, emit, parse, validate
from src.native import build_native, emit_c
from src.ranges import exact_affine

ROOT = Path(__file__).resolve().parents[1]


class ExactTests(unittest.TestCase):
    def test_split_and_unsplit(self):
        forms = [(ROOT/'examples/exact.ax').read_text(),
                 'fn f(n:int){(n+1)*(n+1)-n*n}',
                 'fn f(n:int){let t=n+1; t*t-n*n}']
        for source in forms:
            g = parse(source)
            self.assertEqual(exact_affine(g), (1, 2))
            self.assertIn('return (2 * data + 1)', emit(g, 'auto', 1024))
            for mode in ('auto', 'staged'):
                fn = compile_fn(g, mode)
                for n in (0, -1, 2**63-1, -2**128, 10**5000):
                    self.assertEqual(fn(n), 2*n+1)

    def test_unbounded_guard_and_identity(self):
        g = parse('fn f(n:int){if n>2147483647 {n} else {0}}')
        for mode in ('auto', 'staged'):
            fn = compile_fn(g, mode)
            self.assertEqual(fn(2**500), 2**500)
            self.assertEqual(fn(-2**500), 0)
            self.assertEqual(compile_fn(parse('fn id(n:int){n}'), mode)(2**100), 2**100)
        with self.assertRaisesRegex(ValueError, 'i32'):
            compile_fn(g, 'discover')

    def test_optimizer_limits_do_not_restrict_values(self):
        g = parse('fn f(n:int){' + '*'.join(['n']*34) + '}')
        self.assertIsNone(exact_affine(g))
        self.assertEqual(compile_fn(g, 'auto')(10**50), 10**1700)
        g = parse('fn f(n:int){let u=n*n; u-u}')
        self.assertEqual(exact_affine(g), (0,))
        self.assertEqual(compile_fn(g, 'auto')(10**100), 0)

    def test_boundary(self):
        for x in (2**31, -2**31-1, 2**400):
            validate(x, unbounded=True)
            with self.assertRaises(ValueError):
                validate(x, scalar=True)
        for x in (True, 1.0, '3', [], None):
            with self.assertRaises(ValueError):
                validate(x, unbounded=True)

    def test_large_json_and_standalone(self):
        g = parse((ROOT/'examples/exact.ax').read_text())
        zeros = '0'*5000
        for args in ([sys.executable, 'axiom.py', 'run', 'examples/exact.ax'],
                     [sys.executable, '-I', '-c', emit(g, 'staged', 1024)]):
            out = subprocess.check_output(args+['--stream'], cwd=ROOT, text=True,
                                          input='1'+zeros+'\n-1'+zeros+'\n')
            self.assertEqual(out, '2'+zeros[1:]+'1\n-1'+'9'*5000+'\n')


@unittest.skipUnless(shutil.which('cc'), 'requires cc')
class ReplayTests(unittest.TestCase):
    def compare(self, stages, rows):
        plan = parse('fn f(a:[i32]){a'+stages+'.sum()}')
        oracle = compile_fn(plan, 'staged')
        with TemporaryDirectory() as folder:
            exe = Path(folder)/'sum'
            build_native(emit_c(plan), exe)
            result = subprocess.run([exe, '--stream'], input=''.join(json.dumps(r)+'\n' for r in rows),
                                    text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [str(oracle(r)) for r in rows])
        self.assertEqual(result.stderr, '')

    def test_carry_borrow_and_sign(self):
        rng = random.Random(22)
        rows = [[], [0], [-1, 1], [1, -1, 0], [-2**31], [2**31-1], [0, -1, 2, -3]]
        rows += [[rng.randrange(-2**31, 2**31) for _ in range(n)] for n in range(1, 75)]
        self.compare('.map(x=>x * -2147483648)'*17 +
                     '.map(x=>x - -2147483648).map(x=>x + -1234567890)', rows)
        self.compare('.map(x=>x*1000000000)'*8+'.map(x=>x-1)', rows)

    def test_filters_zero_and_cancellation(self):
        big = '.map(x=>x*2147483647)'*5
        rows = [[1, -1], [-10, 0, 7], [2**31-1, -2**31, 1], [0]]
        self.compare(big+'.filter(x=>x< -2147483648).map(x=>x+9)', rows)
        self.compare(big+'.map(x=>x*0).map(x=>x-1).filter(x=>x==-1)', rows)
        self.compare(big+'.filter(x=>x!=0)', rows)
