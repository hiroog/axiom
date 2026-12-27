import itertools
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from axiom import compile_fn
from src.frontend import parse
from src.fusion import lower
from src.native import build_native, emit_c, kernel
from tests.test_parallel import prepare_openmp

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = parse((ROOT / 'examples/inverse.ax').read_text())


def plan(stages):
    return parse('fn f(a:[i32]) { a' + stages + '.sum() }')


class CountingTests(unittest.TestCase):
    def test_inverse(self):
        self.assertIn('return data.count(0)', lower(SAMPLE, 'auto'))
        self.assertNotIn('100000LL', kernel(SAMPLE))
        self.assertIn('total += (x == (0LL))', kernel(SAMPLE))
        self.assertIn('100000', lower(SAMPLE, 'staged'))

    def test_singleton_and_weight(self):
        p = plan('.filter(x=>x>=2).filter(x=>x<4).filter(x=>x!=3).map(x=>x*-4)')
        self.assertIn('data.count(2) * -8', lower(p, 'fused'))
        self.assertEqual(compile_fn(p, 'auto')([2, 3, 2, 4]), -16)
        self.assertEqual(kernel(p).count('__builtin_mul_overflow'), 1)

    def test_no_scan(self):
        for expr, result in [('.filter(x=>x>5).filter(x=>x<4)', '0'),
                             ('.filter(x=>x==0)', '0'),
                             ('.map(x=>x*0).map(x=>x-5)', 'len(data) * -5')]:
            p = plan(expr)
            self.assertIn('return ' + result, lower(p, 'auto'))
            self.assertNotIn('data[i]', kernel(p))
            self.assertEqual(compile_fn(p, 'auto')([]), 0)

    def test_nonconstant(self):
        p = plan('.filter(x=>x>=2).filter(x=>x<=3)')
        self.assertIn('total += x', lower(p, 'auto'))
        self.assertEqual(compile_fn(p, 'auto')([2, 3, 4]), 5)

    def test_compare_staged(self):
        for op, a, b in itertools.product(['==', '!=', '<', '>', '<=', '>='],
                                          [-2, 0, 1], [-3, 0, 5]):
            p = plan(f'.filter(x=>x{op}1).map(x=>x*{a}).map(x=>x+{b})')
            fast, reference = compile_fn(p, 'auto'), compile_fn(p, 'staged')
            for data in [[], [-2**31, -1, 0, 1, 2, 2**31-1], [1]*11]:
                self.assertEqual(fast(data), reference(data))

    @unittest.skipUnless(shutil.which('cc'), 'requires cc')
    def test_final_product_replay(self):
        p = plan('.filter(x=>x==2).map(x=>x*-2147483648).map(x=>x*1073741824)')
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            exe = Path(folder) / 'count'
            build_native(emit_c(p), exe)
            for n in [0, 1, 2, 3]:
                got = subprocess.check_output([exe], input=json.dumps([4]+[2]*n), text=True)
                self.assertEqual(int(got), -n*2**62)


class ParallelCount(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_openmp(cls)

    def test_learn_and_parallel(self):
        p = plan('.filter(x=>x>0).filter(x=>x!=2).map(x=>x*0).map(x=>x-7)')
        for mode in ('learn', 'auto'):
            exe = self.folder / mode
            build_native(kernel(p, mode, parallel=True) + """
int main(void) {
    static int32_t xs[1048577];
    for (int i = 0; i < 1048577; i++) xs[i] = i % 4;
    int64_t out;
    for (int i = 0; i < 6; i++)
        if (!axiom_sum(xs, 1048577, &out) || out != -7 * 524288) return 1;
}
""", exe, parallel=True)
            subprocess.run([exe], check=True, timeout=20)
