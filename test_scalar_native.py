import json
from itertools import product
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from axiom import parse, compile_fn
from native import build_native, emit_c
from scalar_native import width

ROOT = Path(__file__).resolve().parent
VALUES = [-10**100, -2**63-1, -2**63, -2**31, -1, 0, 1, 98, 99, 100,
          2**31-1, 2**31, 2**63-1, 2**63, 10**100]


class WidthTests(unittest.TestCase):
    def test_boundaries(self):
        for bits, wider in [(32, 64), (64, None)]:
            k = 2**(bits-1)
            self.assertEqual(width((-k, k-1, ())), bits)
            self.assertEqual(width((-k-1, 0, ())), wider)
            self.assertEqual(width((0, k, ())), wider)
        self.assertIsNone(width((-float('inf'), 0, ())))

    def test_limits(self):
        p = parse('fn f(n:int){n+1}')
        with self.assertRaises(ValueError):
            emit_c(p, parallel=True)
        with self.assertRaises(ValueError):
            emit_c(p, 'staged')
        with self.assertRaises(ValueError):
            emit_c(parse('fn f(n:i32){range(0,n).sum()}'))


def has_gmp():
    if not shutil.which('cc'):
        return False
    with tempfile.TemporaryDirectory() as d:
        p = subprocess.run(['cc', '-x', 'c', '-', '-lgmp', '-o', str(Path(d)/'probe')],
                           input='#include <gmp.h>\nint main(void){return 0;}',
                           text=True, capture_output=True)
        return p.returncode == 0


@unittest.skipUnless(has_gmp(), 'requires cc and GMP')
class NativeScalar(unittest.TestCase):
    def run_cases(self, source, cases, invalid=()):
        p = parse(source)
        ref = compile_fn(p, 'staged')
        code = emit_c(p)
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d)/'program'
            build_native(code, exe)
            data = ''.join(json.dumps(x)+'\n' for x in cases)
            result = subprocess.run([exe, '--stream'], input=data, capture_output=True,
                                    text=True, check=True)
            self.assertEqual(result.stdout.splitlines(), [str(ref(x)) for x in cases])
            for bad in invalid:
                failed = subprocess.run([exe], input=bad, text=True, capture_output=True)
                self.assertEqual(failed.returncode, 2, bad)
                self.assertEqual(failed.stdout, '')
        return code

    def test_propagation(self):
        code = self.run_cases((ROOT/'value_ranges.ax').read_text(), list(product(VALUES, repeat=2)),
                              ['[1]', '[1,2,3]', '[1,2]x', '[1,true]', '[0,1]\0'])
        self.assertIn('int32_t v2;', code)
        self.assertNotIn('mpz_mul(', code)
        self.assertNotIn('999', code)

    def test_widen_before_multiply(self):
        cases = [-2**31, -1, 0, 46341, 2**31-1]
        code = self.run_cases('fn f(n:i32){n*n}', cases, ['2147483648', '-2147483649'])
        self.assertIn('(int64_t)(v0) * (int64_t)(v0)', code)
        self.run_cases('fn f(n:i32){let x=n*n; x+x}', cases)

    def test_return_to_small(self):
        code = self.run_cases('fn f(n:int){let s=n*n; let x=s*0; x+1}', VALUES)
        self.assertIn('mpz_mul(', code)
        self.assertIn('int32_t', code)

    def test_mixed(self):
        self.run_cases('fn f(a:int,b:int){let x=if a<0 {1} else {2};'
                       'if x<b {a-x} else {x*b}}', list(product(VALUES, repeat=2)))

    def test_decimal_input(self):
        code = self.run_cases('fn f(n:int){n}', VALUES,
                              ['', '1.0', '+1', '01', '-', '1 2', 'null', '[1]'])
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d)/'large'
            build_native(code, exe)
            digits = '-' + '8'*6000
            self.assertEqual(subprocess.check_output([exe], input=digits, text=True), digits+'\n')

    def check_paths(self, body, inputs, stats, mode='auto'):
        p = parse('fn f(n:int){' + body + '}')
        ref = compile_fn(p, 'staged')
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d)/'program'
            build_native(emit_c(p, mode), exe)
            out = subprocess.run([exe, '--stream', '--stats'], capture_output=True,
                                 input=''.join(f'{x}\n' for x in inputs), text=True, check=True)
        self.assertEqual(out.stdout.splitlines(), [str(ref(x)) for x in inputs])
        self.assertEqual(out.stderr.strip(), stats)

    def test_exact_replay_at_both_limits(self):
        k = 2**63
        self.check_paths('if n<0 {n-1} else {n+1}',
                         [-k-1, -k, -k+1, k-2, k-1, k],
                         'i64=2 wide=2 overflow=2 skipped=0')
        self.check_paths('let x=n*n; x-x', [0, 3037000499, 3037000500, -k, k],
                         'i64=2 wide=1 overflow=2 skipped=0')

    def test_selected_branch_only(self):
        self.check_paths('if n<0 {n*n} else {n}', [2**63-1, -2**63],
                         'i64=1 wide=0 overflow=1 skipped=0')

    def test_learning_and_recovery(self):
        data = [2**62]*12 + [1]*4 + [2**100]*32 + [3]*16
        self.check_paths('n*n', data, 'i64=20 wide=0 overflow=12 skipped=32', 'learn')
        self.check_paths('n*n', data, 'i64=20 wide=32 overflow=12 skipped=0')
        self.check_paths('n*n', [2**62]*11 + [1]*21,
                         'i64=21 wide=0 overflow=11 skipped=0', 'learn')
