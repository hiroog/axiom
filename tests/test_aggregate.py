import ast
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
from tests.test_parallel import prepare_openmp

ROOT = Path(__file__).resolve().parents[1]
AFFINE = parse((ROOT / 'examples/affine.ax').read_text())
ADJUSTED = parse((ROOT / 'examples/adjusted.ax').read_text())


def reduction(stages):
    return parse('fn f(a:[i32]) { a' + stages + '.sum() }')


class AggregateTests(unittest.TestCase):
    def test_syntax_and_hoisting(self):
        self.assertEqual(AFFINE, reduction('.map(n=>n*3).map(n=>n+5)'))
        self.assertIn('return sum(data) * 3 + len(data) * 5', lower(AFFINE, 'auto'))
        self.assertIn('return total * 6 + matches * -5', lower(ADJUSTED, 'auto'))
        for p in (AFFINE, ADJUSTED):
            for loop in (s for s in ast.walk(ast.parse(lower(p, 'auto'))) if isinstance(s, ast.For)):
                self.assertFalse(any(isinstance(item, ast.Mult) for item in ast.walk(loop)))
        for expr in ['x*x', 'x+other', 'x*(2147483647+1)', 'x / 2']:
            with self.assertRaises(ValueError):
                reduction('.map(x=>' + expr + ')')

    def test_nested_and_constant(self):
        for expr, expected in [('-(x-3)*2+x', 9), ('x*x-x*x+4', 8), ('x', 3)]:
            p = reduction('.map(x=>' + expr + ')')
            for mode in ('staged', 'auto'):
                self.assertEqual(compile_fn(p, mode)([1,2]), expected)

    def test_differential(self):
        rng = random.Random(26)
        for _ in range(100):
            a,b,c,d = (rng.randrange(-9, 10) for _ in range(4))
            p = reduction(f'.map(x=>{a}*x+{b}).filter(y=>y<5).map(z=>{c}*z+{d})')
            xs = [rng.randrange(-20, 21) for _ in range(50)] + [-2**31, 2**31-1]
            expected = sum(c*(a*x+b)+d for x in xs if a*x+b<5)
            for mode in ('auto', 'staged'):
                self.assertEqual(compile_fn(p, mode)(xs), expected)
                self.assertEqual(compile_fn(p, mode)([]), 0)

    def test_budget_is_not_a_semantic_limit(self):
        p = reduction('.map(x=>x*2147483647)'*150)
        self.assertEqual(compile_fn(p, 'auto')([2, -1]), 2147483647**150)

    @unittest.skipUnless(shutil.which('cc'), 'requires cc')
    def test_checked_boundary_and_exact_replay(self):
        p = reduction('.map(x=>2147483647*x+2147483647)')
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            exe = Path(folder)/'sum'
            build_native(emit_c(p), exe)
            for xs in ([], [2**31-1]*2, [2**31-1]*3, [-2**31, 2**31-1]*3):
                got = subprocess.check_output([exe], input=str(xs), text=True)
                self.assertEqual(int(got), (sum(xs)+len(xs))*(2**31-1))


class ParallelAffine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_openmp(cls)

    def test_count_and_sum_dispatch(self):
        for mode in ('learn', 'auto'):
            exe = self.folder / mode
            src = kernel(ADJUSTED, mode, parallel=True)
            self.assertIn('reduction(+:total,matches)', src)
            build_native(src + """
int main(void) {
    static int32_t data[1048577];
    int64_t out;
    for (int i=0; i<1048577; ++i) data[i] = i%2 ? 3 : 7;
    for (int t=0; t<12; ++t) {
        if (!axiom_sum(data,1048577,&out) || out!=524289LL*37) return 1;
        if (!axiom_sum(data,0,&out) || out!=0) return 2;
    }
}
""", exe, parallel=True)
            subprocess.run([exe], check=True, timeout=20)
