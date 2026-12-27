import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from src.bounds import analyze_bounds, explain_bounds
from src.frontend import parse
from src.native import build_native, emit_c, kernel

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = parse((ROOT / 'examples/bounded.ax').read_text())


def plan(stages):
    return parse('fn f(a: [i32]) { a' + stages + '.sum() }')


class BoundsTests(unittest.TestCase):
    def test_narrow_then_multiply(self):
        proof = analyze_bounds(SAMPLE)
        self.assertEqual(proof.limit, 9223372)
        self.assertFalse(proof.may_fail)
        self.assertIn('  stage 3: always [-100, 100]', list(explain_bounds(SAMPLE)))
        code = kernel(SAMPLE, parallel=True)
        self.assertNotIn('101LL', code)
        self.assertNotIn('__builtin_mul_overflow', code)
        self.assertIn('n <= 9223372ULL', code)
        self.assertIn('__builtin_add_overflow', code)
        self.assertIn('parallel for simd', code)
        kernel(SAMPLE, 'learn', parallel=True)

    def test_signed_interval(self):
        p = plan('.filter(x => x > -5).filter(x => x < 8).map(x => x * -2)'
                 '.map(x => x - 4).map(x => x + 3)')
        self.assertEqual(analyze_bounds(p).steps[-1].interval, (-15, 7))

    def test_excluded_and_empty(self):
        p = plan('.filter(x => x != 3).filter(x => x != 3)'
                 '.filter(x => x == 3).map(x => x + 42)')
        self.assertEqual([s.action for s in analyze_bounds(p).steps],
                         ['test', 'always', 'never'])
        self.assertNotIn('42LL', kernel(p))

    def test_no_retroactive_proof(self):
        maps = '.map(x => x * -2147483648).map(x => x * -2147483648)'
        zeros = plan(maps + '.filter(x => x == 0)')
        self.assertTrue(analyze_bounds(zeros).may_fail)
        # Only after moving the equality to the input can we remove checks.
        self.assertNotIn('__builtin_mul_overflow', kernel(zeros))
        p = plan(maps + '.filter(x => x != 0)')
        self.assertTrue(analyze_bounds(p).may_fail)
        code = kernel(p, parallel=True)
        self.assertIn('__builtin_mul_overflow', code)
        self.assertNotIn('#pragma omp', code)

    def test_minimum_i64(self):
        p = plan('.filter(x => x == -2147483648).map(x => x * -2147483648)'
                 '.map(x => x * -2)')
        proof = analyze_bounds(p)
        self.assertFalse(proof.may_fail)
        self.assertEqual(proof.bound, 2**63)
        self.assertIn('__builtin_add_overflow', kernel(p))

    @unittest.skipUnless(shutil.which('cc'), 'requires cc')
    def test_native_boundaries_and_replay(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            def check(p, name, cases):
                exe = Path(folder) / name
                build_native(emit_c(p), exe)
                for data, expected in cases:
                    result = subprocess.check_output([exe], input=json.dumps(data), text=True)
                    self.assertEqual(int(result), expected)

            check(SAMPLE, 'sample', [([-2**31, -101, -100, 1, 100, 101, 2**31-1], 10**10)])
            p = plan('.filter(x => x == 2).map(x => x * -2147483648)'
                     '.map(x => x * 1073741824)')
            check(p, 'sum', [([2], -2**62), ([2, 2], -2**63), ([2]*3, -3*2**62)])
            p = plan('.map(x => x * -2147483648).map(x => x * -2147483648)'
                     '.filter(x => x > 0).map(x => x + 1)')
            check(p, 'early', [([3, -3, 0], 3*2**62 + 1)])
