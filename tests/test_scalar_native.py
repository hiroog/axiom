import json
from itertools import product
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from axiom import parse, compile_fn
from src.native import build_native, emit_c
from src.scalar_native import width

ROOT = Path(__file__).resolve().parents[1]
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

    def test_partial_branch_codegen(self):
        g = parse('fn score(x:int,y:int){if y>0 {x+1} else if x<0 {x*x} else {x-1}} '
                  'fn main(x:int,y:int){let t=score(x,y); if x>=0 {t} else {0}}')
        code = emit_c(g)
        self.assertNotIn('mpz_mul(', code)
        self.assertIn('mpz_add', code)
        self.assertIn('mpz_sub', code)

    def test_caller_range_codegen(self):
        g = parse('fn score(x:int){if x>0 {x+1} else {x*x}} '
                  'fn main(x:int){let t=score(x); if x>10 {t} else {0}}')
        code = emit_c(g)
        self.assertIn('mpz_cmp_si(v0, (10L))', code)
        self.assertEqual(code.count('mpz_cmp_si(v0,'), 1)
        self.assertNotIn('mpz_mul(', code)

    def test_transitive_order_codegen(self):
        g = parse('fn score(x:int,z:int){if x>z {x-z} else {x*z}} '
                  'fn main(a:int,b:int,c:int){let t=score(a,c); '
                  'if a>b {if b>c {t} else {0}} else {0}}')
        code = emit_c(g)
        self.assertEqual(code.count('mpz_cmp('), 2)
        self.assertIn('mpz_sub(', code)
        self.assertNotIn('mpz_mul(', code)

    def test_caller_order_codegen(self):
        g = parse('fn score(a:int,b:int){if a>b {a-b} else {a*b}} '
                  'fn main(x:int,y:int){let t=score(x,y); if x>y {t} else {0}}')
        code = emit_c(g)
        self.assertEqual(code.count('mpz_cmp('), 1)
        self.assertIn('mpz_sub(', code)
        self.assertNotIn('mpz_mul(', code)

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

    def test_zero_sum_of_squared_differences(self):
        src = ('fn main(x:int,y:int,z:int){let a=x*x+y*y+z*z; '
               'let b=x*y+y*z+z*x; if a==b {y} else {z}}')
        cases = list(product((-2**240, 0, 1, 2**240), repeat=3))
        code = self.run_cases(src, cases)
        self.assertNotIn('mpz_mul(', code)
        self.assertNotIn('__builtin_mul_overflow', code)

    def test_equal_branch_scaled_square(self):
        src = ('fn main(x:int,y:int,z:int){let d=(x-y)*(x-y)+(y-z)*(y-z); '
               'let total=x*x+y*y+z*z; if d==0 {total} else {x-y}}')
        values = [-2**240, -2**32, 0, 7, 2**31, 2**240]
        code = self.run_cases(src, list(product(values, repeat=3)))
        self.assertEqual(code.count('mpz_mul('), 2)
        self.assertEqual(code.count('__builtin_mul_overflow'), 2)

    def test_polynomial_branch_and_exact_replay(self):
        prefix = 'fn main(x:int,y:int,z:int){let d=(x-y)*(x-y)+(y-z)*(y-z); let t='
        cases = [(x,x,x) for x in (-2**200, -2**40, -3, 0, 1, 2**31, 2**200)]
        cases.extend([(1, 2, 3), (2**200, 0, 0)])
        for expr in ('x*x*x+y*y*y+z*z*z+x+y+z+5', 'x*x*y*z-y*z+7',
                     '0-y*y*y+x*x-3*z+9', 'x*x*x+y*y*y+z*z*z-3*x*y*z'):
            self.run_cases(prefix+expr+'; if d==0 {t} else {0}}', cases)

    def test_caller_equality(self):
        src = ('fn score(a:int,b:int){if a==b {a+b} else {a*b}} '
               'fn main(x:int,y:int){let t=score(y,x); if x==y {t} else {0}}')
        cases = list(product((-2**240, -2**62, 0, 2**62, 2**240), repeat=2))
        code = self.run_cases(src, cases)
        self.assertEqual(code.count('mpz_cmp('), 1)
        self.assertNotIn('mpz_add(', code)

    def test_propagation(self):
        code = self.run_cases((ROOT/'examples/value_ranges.ax').read_text(), list(product(VALUES, repeat=2)),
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

    def test_learning_buckets(self):
        inputs = [3, 2**62, 2**100] * 18
        self.check_paths('n*n', inputs, 'i64=18 wide=18 overflow=18 skipped=0')
        p = parse('fn f(n:int){n*n}')
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d)/'program'
            build_native(emit_c(p, 'learn'), exe)
            out = subprocess.run([exe, '--stream', '--stats'], capture_output=True,
                                 input=''.join(f'{x}\n' for x in inputs), text=True, check=True)
        self.assertEqual(out.stdout.splitlines(), [str(x*x) for x in inputs])
        stats = out.stderr.splitlines()
        self.assertEqual(stats[0], 'i64=9 wide=18 overflow=9 skipped=18')
        self.assertEqual(len(stats), 3)
        for bucket, line in zip(('small', 'large'), stats[1:]):
            self.assertRegex(line, rf'^bucket={bucket} rounds=1 try_ns=\d+ exact_ns=\d+ choice=(try|exact)$')

    def test_measured_policy(self):
        # Exercise the real C policy with deterministic durations. Both paths
        # succeed, so a change of decision must come from timing alone.
        code = emit_c(parse('fn f(n:int){n*n}'), 'learn')
        code = code.replace('int main(', 'int program_main(') + r"""
#include <assert.h>
static void sample(Policy *p, unsigned fast, unsigned slow) {
    for (unsigned i = 0; i < SAMPLES; i++) {
        observe(p, 0, 1, 1 + (i == 0 ? 999999 : fast));
        observe(p, 1, 1, 1 + slow);
    }
}
int main(void) {
    Policy *p = &policies[0];
    sample(p, 150, 100);
    assert(p->exact && p->median[0] == 150 && p->rest == REST);
    mpz_t input[1];
    mpz_init_set_ui(input[0], 3);
    for (unsigned i = 0; i < REST; i++) dispatch(input);
    assert(skipped == REST && !hits && !p->rest);
    sample(p, 95, 100);
    assert(p->exact);
    p->rest = 0;
    sample(p, 40, 100);
    assert(!p->exact && p->rounds == 3);
    dispatch(input);
    assert(hits == 1);
    p->rest = 0;
    observe(p, 0, 1, 2);
    observe(p, 1, 0, 0);
    assert(!p->count && p->rest == REST && p->rounds == 3);
    mpz_clear(input[0]);
}
"""
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d)/'policy'
            build_native(code, exe)
            self.assertEqual(subprocess.check_output([exe]), b'9\n'*239)

    def test_learning_static_path(self):
        self.check_paths('if n<0 {0} else {1}', VALUES,
                         'i64=0 wide=0 overflow=0 skipped=0', 'learn')
