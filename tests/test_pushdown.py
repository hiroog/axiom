import itertools
from pathlib import Path
import unittest

from axiom import compile_fn
from src.conditions import OPS
from src.frontend import Stage, parse
from src.fusion import lower
from src.native import kernel
from src.pushdown import NEVER, inverse, pushdown


def reduction(stages):
    return parse('fn f(a:[i32]) { a' + stages + '.sum() }')


class PushdownTests(unittest.TestCase):
    def test_inverse(self):
        values = [-2**31, -9, -3, -2, -1, 0, 1, 2, 3, 9, 2**31 - 1]
        for a, b, op, k in itertools.product(values, values, OPS, values):
            test = inverse(a, b, op, k)
            for x in values:
                passed = test is None or OPS[test.op](x, test.value)
                self.assertEqual(passed, OPS[op](a*x + b, k), (a, b, op, k, x))

    def test_filter_first(self):
        p = reduction('.map(x=>x*2).filter(x=>x<100)')
        self.assertEqual(pushdown(p), reduction('.filter(x=>x<50).map(x=>x*2)'))
        code = lower(p, 'auto')
        self.assertLess(code.index('x < 50'), code.index('total * 2'))
        self.assertLess(kernel(p).index('x < (50LL)'), kernel(p).index('x * (2LL)'))

    def test_interleaved(self):
        p = reduction('.map(x=>x*-3).filter(x=>x>=-10).map(x=>x+7)'
                      '.filter(x=>x<100).map(x=>x-2).filter(x=>x!=11)')
        q = pushdown(p)
        self.assertEqual(q.stages[:3], (Stage('filter', '<=', 3),
                                       Stage('filter', '>', -31),
                                       Stage('filter', '!=', -2)))
        self.assertEqual(pushdown(q), q)
        oracle = compile_fn(p, 'staged')
        optimized = compile_fn(p, 'auto')
        for x in range(-40, 10):
            self.assertEqual(optimized([x]), oracle([x]))

    def test_constant_and_impossible(self):
        for expr in ['.map(x=>x*2).filter(x=>x==3)',
                     '.map(x=>x*0).filter(x=>x!=0)',
                     '.map(x=>x+1).filter(x=>x<=-2147483648)',
                     '.filter(x=>x>0).map(x=>x*-2).filter(x=>x>=0)']:
            self.assertEqual(pushdown(reduction(expr)).stages, (NEVER,))
        self.assertEqual(pushdown(reduction('.map(x=>x*2).filter(x=>x!=3)')),
                         reduction('.map(x=>x*2)'))

    def test_avoid_overflow_for_rejected_inputs(self):
        p = parse(Path(__file__).resolve().parents[1].joinpath('examples/inverse.ax').read_text())
        self.assertNotIn('__builtin_mul_overflow', kernel(p))
        self.assertIn('parallel for simd', kernel(p, parallel=True))
        kernel(p, 'learn', parallel=True)
        self.assertEqual(compile_fn(p, 'auto')([-2**31, 0, 1, 0, 2**31-1]), 2)

    def test_trace_keeps_order(self):
        p = parse('fn f(a:[i32]) -> int !io { a.map(x=>x*2).trace().filter(x=>x<100).sum() }')
        with self.assertRaisesRegex(ValueError, '!io'):
            pushdown(p)
        code = lower(p, 'auto')
        self.assertLess(code.index('x * 2'), code.index('print('))
        self.assertLess(code.index('print('), code.index('x < 100'))
