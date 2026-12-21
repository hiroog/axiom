from itertools import product
import unittest

from axiom import compile_fn, parse
from conditions import OPS, UNKNOWN, scalar_analysis
from test_conditions import comparisons


class ValueRanges(unittest.TestCase):
    def check(self, body, count):
        p = parse('fn f(a:int,b:int,c:int){' + body + '}')
        self.assertEqual(comparisons(p), count)
        fast, ref = (compile_fn(p, mode) for mode in ('auto', 'staged'))
        for args in product((-10**120, -1, 0, 1, 97, 98, 99, 100, 10**120), repeat=3):
            self.assertEqual(fast(args), ref(args), args)
        return p

    def test_upper_and_lower(self):
        self.check('if a<b {if b<100 {if a<=98 {1} else {2}} else {3}} else {4}', 2)
        self.check('if a<0 {0} else if b>a {if b<=0 {1} else {2}} else {3}', 2)
        self.check('if a<=b {if b<100 {if a<=98 {1} else {2}} else {3}} else {4}', 3)

    def test_holes_and_reverse_order(self):
        self.check('if a!=98 {if c<100 {if b<=c {if a<b {'
                   'if a<98 {1} else {2}} else {3}} else {4}} else {5}} else {6}', 4)

    def test_multiple_strict_edges(self):
        self.check('if b<c {if a<b {if c<=100 {if a>98 {1} else {2}}'
                   ' else {3}} else {4}} else {5}', 3)

    def test_join_and_arithmetic(self):
        p = self.check('let x=if a<b {if b<100 {if a>=0 {a} else {0}} else {0}} else {0};'
                       'let y=x*2+1; if y>197 {999} else {y}', 3)
        self.assertIn('range=[0, 98]', p.describe())
        self.assertIn('range=[1, 197]', p.describe())
        self.check('let x=if a<b {if b<100 {a} else {0}} else {100};'
                   'if x<100 {1} else {2}', 3)

    def test_unbounded_and_zero(self):
        self.check('let x=a*0; if x==0 {1} else {2}', 0)
        self.check('let x=if a<0 {a*b} else {a-b}; if x<=0 {1} else {2}', 2)

    def test_limit_only_affects_analysis(self):
        body = 'let x0=2;' + ''.join(f'let x{i+1}=x{i}*x{i};' for i in range(10))
        p = parse('fn f(a:int){' + body + 'x10}')
        self.assertEqual(scalar_analysis(p)[1][p.result], UNKNOWN)
        self.assertEqual(compile_fn(p, 'auto')(0), 2**1024)

    def test_all_comparisons(self):
        for first, second, third in product(OPS, repeat=3):
            p = parse(f'fn f(a:int,b:int){{if a{first}b {{if b{second}0 {{'
                      f'if a{third}1 {{1}} else {{2}} }} else {{3}} }} else {{4}} }}')
            fast = compile_fn(p, 'auto')
            for a, b in product(range(-2, 4), repeat=2):
                expected = 1 if OPS[third](a, 1) else 2
                if not OPS[second](b, 0):
                    expected = 3
                if not OPS[first](a, b):
                    expected = 4
                self.assertEqual(fast((a, b)), expected)
