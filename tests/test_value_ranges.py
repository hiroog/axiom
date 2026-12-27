import ast
from itertools import product
import unittest

from axiom import compile_fn, emit, parse
from src.conditions import OPS, UNKNOWN, scalar_analysis
from tests.test_conditions import comparisons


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
        ranges = scalar_analysis(p)[1]
        self.assertEqual(ranges[dict(p.names)['x8']], UNKNOWN)
        # A later square recovers the sign without recovering the exact value.
        self.assertEqual(ranges[p.result], (0, float('inf'), frozenset()))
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


class OffsetTests(unittest.TestCase):
    def test_all_comparisons_and_directions(self):
        for op, shift in product(OPS, (-3, 0, 4)):
            with self.subTest(op=op, shift=shift):
                src = ('fn main(x:int){let a=5+x; let b=x+10; '
                       f'let c=b-{5-shift}; if a{op}c {{1}} else {{0}}}}')
                p = parse(src)
                self.assertEqual(comparisons(p, 'staged'), 1)
                self.assertEqual(comparisons(p), 0)
                fn = compile_fn(p, 'auto')
                for x in (-2**240, -1, 0, 1, 2**240):
                    self.assertEqual(fn(x), int(OPS[op](x+5, x+5+shift)))

    def test_nested_opaque_base_and_computed_constant(self):
        p = parse('fn main(x:int){let a=x*x; let k=2*3; let b=a+k; '
                  'if x<0 {if b>a {11} else {22}} else {if a>=b {33} else {44}}}')
        self.assertEqual(comparisons(p), 1)
        fn = compile_fn(p, 'auto')
        self.assertEqual([fn(x) for x in (-2**240, 0, 2**240)], [11, 44, 44])

    def test_distinct_bases_and_reverse_subtraction(self):
        for expr in ('1-x', 'y+1', 'x+y', 'x-y', 'x*2'):
            with self.subTest(expr=expr):
                p = parse('fn main(x:int,y:int){let z='+expr+'; if z>x {1} else {0}}')
                self.assertEqual(comparisons(p), 1)
                fast, ref = (compile_fn(p, mode) for mode in ('auto', 'staged'))
                for args in product((-2**180, -1, 0, 1, 2**180), repeat=2):
                    self.assertEqual(fast(args), ref(args))

    def test_analysis_budget_fallback(self):
        body = 'let k0=2;' + ''.join(f'let k{i+1}=k{i}*k{i};' for i in range(8))
        p = parse('fn main(x:int){'+body+'let y=x+k8; if y>x {1} else {0}}')
        self.assertEqual(comparisons(p), 1)
        self.assertEqual(compile_fn(p, 'auto')(-2**300), 1)


class AffineComparisonTests(unittest.TestCase):
    def test_equivalent_coefficients(self):
        cases = [('x*2+3', 'x+x+5', 3, 5),
                 ('-2*(x+1)', '0-x-x-2', -2, -2),
                 ('(x+y)*2+1', 'y+y+2*x', 1, 0),
                 ('3*(x-y)+y', 'x+x+x-y-y', 0, 0),
                 ('(x+y)*0', 'x-x', 0, 0),
                 ('x*x+x*x', '2*(x*x)+1', 0, 1)]
        for left, right, a, b in cases:
            for op, compare in OPS.items():
                with self.subTest(left=left, right=right, op=op):
                    g = parse(f'fn main(x:int,y:int){{let a={left}; let b={right}; '
                              f'if a{op}b {{1}} else {{0}}}}')
                    self.assertEqual(comparisons(g, 'staged'), 1)
                    self.assertEqual(comparisons(g), 0)
                    fn = compile_fn(g, 'auto')
                    for args in ((0, 1), (2**300, -2**240), (-2**300, 2**300)):
                        self.assertEqual(fn(args), int(compare(a, b)))

    def test_unproven_relations_stay_dynamic(self):
        for other in ('3*x+5', '2*y+5', 'x*y+5', 'x*x+4', '2*(x-y)+5'):
            with self.subTest(other=other):
                g = parse('fn main(x:int,y:int){let a=2*x+3; let b='+other+
                          '; if a<b {1} else {0}}')
                self.assertEqual(comparisons(g), 1)
                fast, ref = (compile_fn(g, mode) for mode in ('auto', 'staged'))
                for pair in product((-2**300, -2, 0, 2, 2**300), repeat=2):
                    self.assertEqual(fast(pair), ref(pair))

    def test_coefficient_budget_does_not_truncate(self):
        body = 'let v0=x;' + ''.join(f'let v{i+1}=v{i}*65536;' for i in range(16))
        g = parse('fn main(x:int){'+body+'let a=v16+x; if a>x {1} else {0}}')
        self.assertEqual(comparisons(g), 1)
        fn = compile_fn(g, 'auto')
        self.assertEqual([fn(x) for x in (-1, 0, 1)], [0, 0, 1])


class PolynomialComparisonTests(unittest.TestCase):
    def test_expanded_products(self):
        cases = [('(x+1)*(x+1)', 'x*x+2*x', 1),
                 ('(x-y)*(x+y)', 'x*x-y*y', 0),
                 ('(x-2)*(y+3)', 'y*x+3*x-2*y', -6),
                 ('(x+y)*(x+y)*(x+y)', 'x*x*x+3*x*x*y+3*x*y*y+y*y*y', 0),
                 ('(x*x-1)*(x*x-1)', 'x*x*x*x-2*x*x', 1)]
        for left, right, delta in cases:
            for op, compare in OPS.items():
                with self.subTest(left=left, op=op):
                    g = parse(f'fn main(x:int,y:int){{let a={left}; let b={right}; '
                              f'if a{op}b {{1}} else {{0}}}}')
                    self.assertEqual(comparisons(g, 'staged'), 1)
                    self.assertEqual(comparisons(g), 0)
                    fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
                    for args in ((0, 0), (-3, 2), (2**300, -2**240)):
                        self.assertEqual(fast(args), int(compare(delta, 0)))
                        self.assertEqual(fast(args), ref(args))

    def test_no_partial_expansion(self):
        for left, right in [('(x+1)*(x+1)', 'x*x+3*x'),
                            ('(x-y)*(x+y)', 'x*x-y*x'),
                            ('x*x*x*x*x', 'x*x*x*x'),
                            ('(x+y+1)*(x+y+1)', 'x*x+2*y*x+y*y+2*x')]:
            with self.subTest(left=left, right=right):
                g = parse(f'fn main(x:int,y:int){{let a={left}; let b={right}; '
                          'if a>b {1} else {0}}')
                self.assertEqual(comparisons(g), 1)
                fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
                for args in product((-2**240, -1, 0, 1, 2, 2**240), repeat=2):
                    self.assertEqual(fast(args), ref(args))

    def test_term_limit_keeps_full_value(self):
        g = parse('fn main(x:int,y:int,z:int,w:int){let a=(x+y+z+w)*(x+y+z+w);'
                  'let b=x*x+y*y+z*z+w*w+2*x*y+2*x*z+2*x*w+2*y*z;'
                  'if a==b {1} else {0}}')
        self.assertEqual(comparisons(g), 1)
        fn = compile_fn(g, 'auto')
        self.assertEqual(fn((1, 2, 3, 0)), 1)
        self.assertEqual(fn((1, 2, 3, 4)), 0)


class SquareSignTests(unittest.TestCase):
    def test_zero_boundary(self):
        for op, compare in OPS.items():
            for shift in (-1, 0, 1):
                with self.subTest(op=op, shift=shift):
                    g = parse(f'fn main(x:int){{let a=x*x+({shift}); '
                              f'if a{op}0 {{1}} else {{0}}}}')
                    fn = compile_fn(g, 'auto')
                    for x in (-2**300, -1, 0, 1, 2**300):
                        self.assertEqual(fn(x), int(compare(x*x+shift, 0)))
                    if shift >= 0:
                        dynamic = shift == 0 and op in ('>', '<=', '==', '!=')
                        self.assertEqual(comparisons(g), int(dynamic))

    def test_squares_after_cancellation_and_in_branches(self):
        cases = [('x+y+x*x+2*y*y+1', 'y+x', '>'),
                 ('y+x', 'x+y+x*x+1', '<'),
                 ('x-y-x*x', 'x-y', '<='),
                 ('x*x*y*y+1', '0', '!='),
                 ('(x-y)*(x-y)', '0', '>='),
                 ('x*x*x*x', '0', '>='),
                 ('0-x*x-1', '0', '<')]
        for left, right, op in cases:
            with self.subTest(left=left):
                g = parse(f'fn main(x:int,y:int){{let a={left}; let b={right}; '
                          f'if a{op}b {{1}} else {{0}}}}')
                self.assertEqual(comparisons(g), 0)
                fast, ref = (compile_fn(g, mode) for mode in ('auto', 'staged'))
                for args in product((-2**240, -1, 0, 1, 2**240), repeat=2):
                    self.assertEqual(fast(args), 1)
                    self.assertEqual(fast(args), ref(args))
        g = parse('fn main(x:int){let a=if x<0 {x*x} else {x}; if a<0 {1} else {0}}')
        self.assertEqual(comparisons(g), 1)

    def test_mixed_sign_and_odd_factors(self):
        for expr in ('x*y', 'x*x*x*y', 'x*x-y*y', 'x*x*x', 'x*x+y'):
            with self.subTest(expr=expr):
                g = parse(f'fn main(x:int,y:int){{let a=x+{expr}; if a>=x {{1}} else {{0}}}}')
                self.assertEqual(comparisons(g), 1)
                fast, ref = (compile_fn(g, mode) for mode in ('auto', 'staged'))
                for args in product((-2**240, -1, 0, 1, 2**240), repeat=2):
                    self.assertEqual(fast(args), ref(args))


class VertexTests(unittest.TestCase):
    def test_integer_vertex_and_zero_boundary(self):
        for c in (9, 10):
            for op, compare in OPS.items():
                with self.subTest(c=c, op=op):
                    g = parse(f'fn main(x:int){{let a=x*x-6*x+{c}; '
                              f'if a{op}0 {{1}} else {{0}}}}')
                    dynamic = c == 9 and op in ('>', '<=', '==', '!=')
                    self.assertEqual(comparisons(g), int(dynamic))
                    fn = compile_fn(g, 'auto')
                    for x in (-2**300, 2, 3, 4, 2**300):
                        self.assertEqual(fn(x), int(compare((x-3)**2+c-9, 0)))

    def test_between_integers_and_separable_variables(self):
        cases = [('2*x+3', 'x*x+5', '<'),
                 ('4*x*x-4*x+1', '0', '>'),
                 ('0-4*x*x-4*x-1', '0', '<'),
                 ('3*x*x+5*x+2', '0', '>='),
                 ('2*x*x+3*y*y+5', '4*x+5*y', '>'),
                 ('x*x-6*x+10+y*y*y*y', '0', '>')]
        for a, b, op in cases:
            with self.subTest(a=a):
                g = parse(f'fn main(x:int,y:int){{let a={a}; let b={b}; '
                          f'if a{op}b {{1}} else {{0}}}}')
                self.assertEqual(comparisons(g), 0)
                fast, ref = (compile_fn(g, mode) for mode in ('auto', 'staged'))
                for args in product((-2**180, -2, -1, 0, 1, 2, 3, 2**180), repeat=2):
                    self.assertEqual(fast(args), 1)
                    self.assertEqual(fast(args), ref(args))

    def test_indefinite_or_unmatched_terms(self):
        for expr in ('x*x-6*x+10+y', 'x*x-6*x+10-y*y',
                     'x*x-6*x+10+x*y', 'x*x-6*x+8', '3*x*x+5*x+2'):
            with self.subTest(expr=expr):
                g = parse('fn main(x:int,y:int){let a='+expr+'; if a>0 {1} else {0}}')
                self.assertEqual(comparisons(g), 1)
                fast, ref = (compile_fn(g, mode) for mode in ('auto', 'staged'))
                for args in product((-10, -1, 0, 1, 2, 3, 4), repeat=2):
                    self.assertEqual(fast(args), ref(args))

    def test_extrema_without_rounding(self):
        from src.conditions import _integer_extremum
        for a in (-11, -2, -1, 1, 2, 11):
            for b in range(-25, 26):
                values = [a*x*x + b*x for x in range(-30, 31)]
                self.assertEqual(_integer_extremum(a, b),
                                 min(values) if a > 0 else max(values))
        k = 2**200 + 7
        self.assertEqual(_integer_extremum(1, -2*k-1), -k*(k+1))


class CoupledQuadraticTests(unittest.TestCase):
    def test_rotated_and_shifted_squares(self):
        cases = [('x*x-2*x*y+y*y+1', '0', '>'),
                 ('2*x*y', 'x*x+y*y+1', '<'),
                 ('4*x*x+12*x*y+9*y*y+4*x+6*y+1', '0', '>='),
                 ('0', 'x*x+2*x*y+y*y+2*x+2*y+2', '<'),
                 ('0-x*x+2*x*y-y*y-1', '0', '<'),
                 ('2*x*x+3*x*y+2*y*y+1', '0', '>'),
                 ('2*x*x+2*x*y+y*y-x', '0', '>='),
                 ('x*x+2*x*y+y*y+x*x*x', 'x*x*x', '>=')]
        for a, b, op in cases:
            with self.subTest(a=a, b=b):
                g = parse(f'fn main(x:int,y:int){{let a={a}; let b={b}; '
                          f'if a{op}b {{1}} else {{0}}}}')
                self.assertEqual(comparisons(g, 'staged'), 1)
                self.assertEqual(comparisons(g), 0)
                fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
                for args in product((-2**200, -3, -1, 0, 1, 2, 2**200), repeat=2):
                    self.assertEqual(fast(args), 1)
                    self.assertEqual(fast(args), ref(args))

    def test_zero_boundary_and_unbounded_directions(self):
        for expr in ('x*x-2*x*y+y*y', 'x*x-3*x*y+y*y+1',
                     'x*x-2*x*y+y*y+x+1', 'x*x+x*y+1',
                     'x*x-2*x*y+y*y+1-x*x*x', 'x*x+2*x*y+2*y*y-3'):
            with self.subTest(expr=expr):
                g = parse('fn main(x:int,y:int){let a='+expr+'; if a>0 {1} else {0}}')
                self.assertEqual(comparisons(g), 1)
                fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
                values = set()
                for args in product((-2**240, -3, -1, 0, 1, 2, 2**240), repeat=2):
                    values.add(fast(args))
                    self.assertEqual(fast(args), ref(args))
                self.assertEqual(values, {0, 1})

    def test_third_variable_is_not_discarded(self):
        g = parse('fn main(x:int,y:int,z:int){let a=x*x-2*x*y+y*y+1-z*z; '
                  'if a>0 {1} else {0}}')
        self.assertEqual(comparisons(g), 1)
        fn = compile_fn(g, 'auto')
        self.assertEqual([fn((3, 3, z)) for z in (0, 1, 2)], [1, 0, 0])

    def test_bounds_contain_integer_values(self):
        from src.conditions import _difference_range
        keys = [(0, 0), (0, 1), (1, 1), (0,), (1,)]
        for a, b, c, d, e in product(range(-2, 3), repeat=5):
            if not b:
                continue
            terms = dict(zip(keys, (a, b, c, d, e)))
            lo, hi, _ = _difference_range((terms, 1), ({}, 0))
            for x, y in product(range(-3, 4), repeat=2):
                value = a*x*x+b*x*y+c*y*y+d*x+e*y+1
                self.assertTrue(lo <= value <= hi, (terms, x, y, lo, value, hi))


class MultivariateSquareTests(unittest.TestCase):
    def test_cycle_with_zero_direction(self):
        expr = '2*x*x+2*y*y+2*z*z-2*x*y-2*y*z-2*z*x'
        for op, compare in OPS.items():
            g = parse(f'fn main(x:int,y:int,z:int){{let a={expr}; if a{op}0 {{1}} else {{0}}}}')
            self.assertEqual(comparisons(g), 2 if op not in ('>=', '<') else 0)
            if op not in ('>=', '<'):
                self.assertEqual(arithmetic_count(g), 0)
            fn = compile_fn(g, 'auto')
            for x, y, z in product((-2**220, -1, 0, 1, 2**220), repeat=3):
                total = (x-y)**2 + (y-z)**2 + (z-x)**2
                self.assertEqual(fn((x,y,z)), int(compare(total, 0)))

    def test_shifted_and_signed_bounds(self):
        cases = [('x*x+y*y+z*z-2*x*y+2*x-2*y+2', '>'),
                 ('2*x*x+2*y*y+z*z+2*x*y-2*x+1', '>'),
                 ('0-2*x*x-2*y*y-z*z-2*x*y+2*x-1', '<'),
                 ('x*x+2*x*y+y*y+z*z+2*z+1', '>='),
                 ('x*x+y*y+z*z+2*x*y+2*y*z+2*z*x', '>=')]
        for expr, op in cases:
            with self.subTest(expr=expr):
                g = parse(f'fn main(x:int,y:int,z:int){{let a={expr}; if a{op}0 {{1}} else {{0}}}}')
                self.assertEqual(comparisons(g), 0)
                fast, ref = (compile_fn(g, mode) for mode in ('auto', 'staged'))
                for args in product((-2**160, -1, 0, 1, 2**160), repeat=3):
                    self.assertEqual(fast(args), 1)
                    self.assertEqual(ref(args), 1)

    def test_unbounded_directions(self):
        for expr in ('x*x+y*y+z*z-2*x*y-2*y*z-2*z*x',
                     'x*x+y*y+z*z-2*x*y+x', 'x*y+z*z',
                     'x*x+2*x*y+y*y+2*y*z+z*z', 'x*x+2*x*y+y*y-z*z*z'):
            with self.subTest(expr=expr):
                g = parse('fn main(x:int,y:int,z:int){let a='+expr+'; if a>=0 {1} else {0}}')
                self.assertEqual(comparisons(g), 1)
                fast, ref = (compile_fn(g, mode) for mode in ('auto', 'staged'))
                values = set()
                for args in product(range(-2, 3), repeat=3):
                    self.assertEqual(fast(args), ref(args))
                    values.add(fast(args))
                self.assertEqual(values, {0, 1})

    def test_variable_budget_and_large_coefficients(self):
        from src.conditions import _difference_range
        for n in (4, 8, 9):
            left = {(i, i): 1 for i in range(n-1)}
            right = {(0, 1): 2, (n-1, n-1): -1}
            domain = _difference_range((left, 0), (right, 0))
            self.assertEqual(domain, UNKNOWN if n > 8 else (0, float('inf'), frozenset()))
        k = 2**200
        terms = {(0,0): k, (1,1): k, (2,2): 1, (0,1): 2*k+1}
        self.assertEqual(_difference_range((terms, 0), ({}, 0)), UNKNOWN)


def arithmetic_count(g, mode='auto'):
    tree = ast.parse(emit(g, mode, 1024))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
    return sum(isinstance(n, ast.BinOp) for n in ast.walk(main))


class SquareForestTests(unittest.TestCase):
    def test_weighted_and_disconnected(self):
        for expr, count in [('2*(x-y)*(x-y)+3*(y-z)*(y-z)', 2),
                            ('(x-y)*(x-y)+(z-w)*(z-w)', 2),
                            ('(x-y)*(x-y)', 1)]:
            g = parse('fn main(x:int,y:int,z:int,w:int){let a='+expr+
                      '; if a!=0 {z} else {0}}')
            self.assertEqual(comparisons(g), count)
            self.assertEqual(arithmetic_count(g), 0)
            self.assertGreater(arithmetic_count(g, 'staged'), 0)
            fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
            for args in product((-2**260, 0, 1), repeat=4):
                self.assertEqual(fast(args), ref(args))

    def test_signed_difference_and_shared_value(self):
        for op in OPS:
            src = ('fn main(x:int,y:int,z:int){let a=x*y+y*z+z*x; '
                   'let b=x*x+y*y+z*z; if a'+op+'b {z-x} else {y+x}}')
            g = parse(src)
            fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
            for args in product((-1, 0, 2**200), repeat=3):
                self.assertEqual(fast(args), ref(args))
        g = parse('fn main(x:int,y:int){let a=(x-y)*(x-y); if a==0 {x} else {a}}')
        self.assertGreater(arithmetic_count(g), 0)
        self.assertEqual(compile_fn(g, 'auto')((2, 7)), 25)

    def test_reject_near_misses(self):
        for expr in ('x*x-3*x*y+y*y', 'x*x-2*x*y+y*y-1',
                     '(x-y)*(x-y)-(y-z)*(y-z)', '(x-y)*(x-y)+z'):
            g = parse('fn main(x:int,y:int,z:int){let a='+expr+'; if a==0 {1} else {0}}')
            self.assertGreater(arithmetic_count(g), 0)
            fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
            for args in product(range(-2, 3), repeat=3):
                self.assertEqual(fast(args), ref(args))


class EqualBranchTests(unittest.TestCase):
    def test_lazy_scaled_square(self):
        src = ('fn main(x:int,y:int,z:int){let d=(x-y)*(x-y)+(y-z)*(y-z); '
               'let total=x*x+y*y+z*z; if d==0 {total} else {0}}')
        g = parse(src)
        self.assertEqual(arithmetic_count(g), 2)
        main = next(n for n in ast.parse(emit(g, 'auto', 1024)).body
                    if isinstance(n, ast.FunctionDef) and n.name == 'main')
        self.assertIsInstance(main.body[0].value.body.body, ast.BinOp)
        fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
        for args in product((-2**300, -1, 0, 1, 2**300), repeat=3):
            self.assertEqual(fast(args), ref(args))

    def test_inverted_guard_and_unrelated_component(self):
        for expr, count in [('y-x', 2), ('y+y', 3), ('y-z', 3), ('y*w', 3)]:
            src = ('fn main(x:int,y:int,z:int,w:int){let d=(x-y)*(x-y)+(z-w)*(z-w); '
                   'if d!=0 {x-y} else {'+expr+'}}')
            g = parse(src)
            self.assertEqual(arithmetic_count(g), count)
            fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
            for args in product((-3, 0, 2), repeat=4):
                self.assertEqual(fast(args), ref(args))

    def test_shared_and_fallback(self):
        for expr in ('x*x+y*y', 'x*x-y*y+7', 'x*x*x+y*y*y', '0-x*x-y*y',
                     '2147483647*x+y'):
            g = parse('fn main(x:int,y:int){let d=(x-y)*(x-y); let a='+expr+
                      '; let b=if d==0 {a} else {x-y}; b+a}')
            fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
            for args in product((-2**180, 0, 7), repeat=2):
                self.assertEqual(fast(args), ref(args))


class EqualPolynomialTests(unittest.TestCase):
    def test_all_cubes_cancel(self):
        g = parse('fn main(x:int,y:int,z:int){let d=(x-y)*(x-y)+(y-z)*(y-z); '
                  'let t=x*x*x+y*y*y+z*z*z-3*x*y*z; if d==0 {t} else {0}}')
        self.assertEqual(comparisons(g), 0)
        self.assertEqual(arithmetic_count(g), 0)
        self.assertGreater(arithmetic_count(g, 'staged'), 0)
        self.assertEqual(compile_fn(g, 'auto')((1, 2, 3)), 0)

    def test_horner_and_limits(self):
        for expr in ('x*x*x+y*y*y+z*z*z+x+y+z+5', 'x*x*y*z-y*z+7',
                     '0-y*y*y+x*x-3*z+9', 'x+y+7', 'x*x+2*y*z-5',
                     '2147483647*x+y+1', 'x*x*x*x*x+y'):
            with self.subTest(expr=expr):
                g = parse('fn main(x:int,y:int,z:int){let d=(x-y)*(x-y)+(y-z)*(y-z); '
                          'let t='+expr+'; if d!=0 {x-z} else {t}}')
                fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
                for args in product((-2**200, -1, 0, 1, 2**200), repeat=3):
                    self.assertEqual(fast(args), ref(args))
        g = parse('fn main(x:int,y:int,z:int){let d=(x-y)*(x-y)+(y-z)*(y-z); '
                  'let t=x*x*x+y*y*y+z*z*z+x+y+z+5; if d==0 {t} else {0}}')
        self.assertEqual(arithmetic_count(g), 5)
        self.assertEqual(comparisons(g), 2)


class PartialBranchTests(unittest.TestCase):
    def test_residual_test_budget(self):
        for n, count in ((8, 9), (9, 11)):
            body = ''.join(f'if y<{i} {{{i}}} else ' for i in range(n)) + '{x}'
            g = parse('fn score(x:int,y:int){if x<0 {x*x} else {'+body+'}} '
                      'fn main(x:int,y:int){let t=score(x,y); if x>=0 {t} else {0}}')
            self.assertEqual(comparisons(g), count)
            fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
            for args in product((-1, 0, 17), range(-1, 11)):
                self.assertEqual(fast(args), ref(args))

    def test_unresolved_outer_and_inner_tests(self):
        for score in ('if y>0 {x+1} else if x<0 {x*x} else {x-1}',
                      'if x>=0 {if y>0 {x+1} else {x-1}} else {x*x}'):
            g = parse('fn score(x:int,y:int){'+score+'} '
                      'fn main(x:int,y:int){let t=score(x,y); if x>=0 {t} else {0}}')
            self.assertEqual(comparisons(g, 'staged'), 3)
            self.assertEqual(comparisons(g), 2)
            fast = compile_fn(g, 'auto')
            for x, y in product((-2**200, -1, 0, 1, 2**200), repeat=2):
                self.assertEqual(fast((x, y)), 0 if x < 0 else x + (1 if y > 0 else -1))

    def test_combined_path_facts(self):
        for src in (
            'fn score(x:int,y:int,z:int){if y>z {if x>z {x-z} else {x*z}} else {y}} '
            'fn main(a:int,b:int,c:int){let t=score(c,b,a); if c>b {t} else {0}}',
            'fn score(x:int,y:int,z:int){if z>0 {if x==y {x+y} else {x*y}} else {z}} '
            'fn main(a:int,b:int,c:int){let t=score(a,b,c); if a==b {t} else {0}}',
        ):
            g = parse(src)
            self.assertEqual(comparisons(g), 2)
            fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
            for args in product((-2**200, -1, 0, 1, 2**200), repeat=3):
                self.assertEqual(fast(args), ref(args))

    def test_partial_result_is_local(self):
        g = parse('fn score(x:int,y:int){if y>0 {x+1} else if x<0 {x*x} else {x-1}} '
                  'fn main(x:int,y:int){let t=score(x,y); let u=if x>=0 {t} else {0}; u+t}')
        self.assertEqual(comparisons(g), 3)  # Do not duplicate the shared score.
        fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
        for args in product((-2**200, -1, 0, 1, 2**200), repeat=2):
            self.assertEqual(fast(args), ref(args))


class CallerRangeTests(unittest.TestCase):
    def test_literal_bounds(self):
        cases = (-2**200, -2, -1, 0, 1, 2, 2**200)
        for outer, inner, limit, positive in product(OPS, OPS, (-1, 0, 1), (True, False)):
            arms = '{t} else {7}' if positive else '{7} else {t}'
            with self.subTest(outer=outer, inner=inner, limit=limit, positive=positive):
                g = parse(f'fn score(x:int){{if x{inner}0 {{x+1}} else {{x*x}}}} '
                          f'fn main(x:int){{let t=score(x); if x{outer}{limit} {arms}}}')
                fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
                outcomes = set()
                for x in cases:
                    if OPS[outer](x, limit) == positive:
                        outcomes.add(OPS[inner](x, 0))
                    self.assertEqual(fast(x), ref(x))
                self.assertEqual(comparisons(g), 1 if len(outcomes) == 1 else 2)

    def test_order_and_exclusions(self):
        for first, second in [('y>=0', 'x>y'), ('x>y', 'y>=0'),
                              ('x>=0', 'x!=0'), ('x!=0', 'x>=0')]:
            g = parse('fn score(x:int){if x>0 {x+1} else {x*x}} '
                      'fn main(x:int,y:int){let t=score(x); '
                      'if '+first+' {if '+second+' {t} else {0}} else {0}}')
            self.assertEqual(comparisons(g), 2)
            fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
            for args in product((-2**200, -1, 0, 1, 2**200), repeat=2):
                self.assertEqual(fast(args), ref(args))

    def test_shared_result(self):
        g = parse('fn score(x:int){if x>0 {x+1} else {x*x}} '
                  'fn main(x:int){let t=score(x); let r=if x>10 {t} else {0}; r+t}')
        fast = compile_fn(g, 'auto')
        for x in (-2**200, 0, 1, 10, 11, 2**200):
            self.assertEqual(fast(x), (x+1 if x>0 else x*x) * (2 if x>10 else 1))


class CallerOrderTests(unittest.TestCase):
    def test_transitive_comparisons(self):
        # Three distinct representatives cover every relative order, including ties.
        cases = list(product((-2**200, 0, 2**200), repeat=3))
        for first, second, inner in product(OPS, repeat=3):
            with self.subTest(first=first, second=second, inner=inner):
                g = parse('fn score(x:int,z:int){if z'+inner+'x {x-z} else {x*z}} '
                          'fn main(a:int,b:int,c:int){let t=score(a,c); '
                          'if a'+first+'b {if b'+second+'c {t} else {1}} else {2}}')
                fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
                outcomes = set()
                for a, b, c in cases:
                    if OPS[first](a, b) and OPS[second](b, c):
                        outcomes.add(OPS[inner](c, a))
                    self.assertEqual(fast((a,b,c)), ref((a,b,c)))
                self.assertEqual(comparisons(g), 2 if len(outcomes) == 1 else 3)

    def test_transitive_false_branches(self):
        g = parse('fn score(x:int,z:int){if x>z {x-z} else {x*z}} '
                  'fn main(a:int,b:int,c:int,d:int){let t=score(a,d); '
                  'if a<=b {0} else if b<c {1} else if c<d {2} else {t}}')
        self.assertEqual(comparisons(g), 3)
        fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
        for args in product((-3, 0, 1, 2**160), repeat=4):
            self.assertEqual(fast(args), ref(args))

    def test_transitive_shared_result(self):
        g = parse('fn score(x:int,z:int){if x>z {x-z} else {x*z}} '
                  'fn main(a:int,b:int,c:int){let t=score(a,c); '
                  'let r=if a>b {if b>c {t} else {0}} else {0}; r+t}')
        fast = compile_fn(g, 'auto')
        for a, b, c in product((-3, 0, 1, 2**160), repeat=3):
            score = a-c if a > c else a*c
            self.assertEqual(fast((a,b,c)), 2*score if a > b > c else score)


class CallerEqualityTests(unittest.TestCase):
    def test_direct_guard_and_polynomial(self):
        for op, branches in [('==', '{t} else {0}'), ('!=', '{0} else {t}')]:
            g = parse('fn score(x:int,y:int){x*x+y*y} '
                      'fn main(x:int,y:int){let t=score(x,y); if x'+op+'y '+branches+'}')
            self.assertEqual(arithmetic_count(g), 2)
            self.assertEqual(comparisons(g), 1)
            fast = compile_fn(g, 'auto')
            for x, y in product((-2**200, 0, 1), repeat=2):
                self.assertEqual(fast((x,y)), 2*x*x if x == y else 0)

    def test_caller_order(self):
        for outer, inner, reverse, positive in product(OPS, OPS, (False, True), (False, True)):
            args = 'y,x' if reverse else 'x,y'
            arms = '{t} else {0}' if positive else '{0} else {t}'
            g = parse('fn score(a:int,b:int){if a'+inner+'b {a-b} else {a*b}} '
                      'fn main(x:int,y:int){let t=score('+args+'); if x'+outer+'y '+arms+'}')
            cases = list(product((-2**200, -1, 0, 1, 2**200), repeat=2))
            possible = {OPS[inner](y,x) if reverse else OPS[inner](x,y)
                        for x,y in cases if OPS[outer](x,y) == positive}
            with self.subTest(outer=outer, inner=inner, reverse=reverse, positive=positive):
                fast, ref = (compile_fn(g, m) for m in ('auto', 'staged'))
                for pair in cases:
                    self.assertEqual(fast(pair), ref(pair))
                if len(possible) == 1:
                    self.assertLessEqual(comparisons(g), 1)

    def test_caller_order_shared_result(self):
        g = parse('fn score(a:int,b:int){if a>b {a-b} else {a*b}} '
                  'fn main(x:int,y:int){let t=score(x,y); let r=if x>y {t} else {0}; r+t}')
        fast = compile_fn(g, 'auto')
        for x, y in product((-2**200, -1, 0, 1, 2**200), repeat=2):
            self.assertEqual(fast((x, y)), 2*(x-y) if x > y else x*y)

    def test_producer_comparisons_and_argument_order(self):
        for op, compare in OPS.items():
            src = ('fn score(a:int,b:int){if a'+op+'b {a+b} else {a*b}} '
                   'fn main(x:int,y:int){let t=score(y,x); if x==y {t} else {x-y}}')
            g = parse(src)
            self.assertEqual(comparisons(g, 'staged'), 2)
            self.assertEqual(comparisons(g), 1)
            fast, ref = (compile_fn(g, m) for m in ('auto','staged'))
            for x, y in product((-2**200, -1, 0, 1, 2**200), repeat=2):
                expected = (2*x if compare(x,y) else x*x) if x == y else x-y
                self.assertEqual(fast((x,y)), expected)
                self.assertEqual(ref((x,y)), expected)

    def test_square_proof_and_nested_helpers(self):
        g = parse('fn inner(a:int,b:int){if a<b {a*b} else {a+b}} '
                  'fn outer(a:int,b:int,c:int){let r=inner(b,c); if a==b {r} else {b*c}} '
                  'fn main(x:int,y:int,z:int){let t=outer(x,y,z); '
                  'let d=(x-y)*(x-y)+(y-z)*(y-z); if d==0 {t} else {0}}')
        self.assertEqual(comparisons(g), 2)
        self.assertEqual(arithmetic_count(g), 1)
        fast = compile_fn(g, 'auto')
        for args in product((-2**200, 0, 1), repeat=3):
            self.assertEqual(fast(args), 2*args[0] if len(set(args)) == 1 else 0)

    def test_shared_and_unproven_uses(self):
        for body in ('let r=if x==y {t} else {0}; r+t', 'if x==z {t} else {0}',
                     'if x<y {t} else {x}', 'if x!=y {t} else {0}'):
            g = parse('fn score(a:int,b:int){if a==b {a+b} else {a*b}} '
                      'fn main(x:int,y:int,z:int){let t=score(x,y); '+body+'}')
            fast, ref = (compile_fn(g, m) for m in ('auto','staged'))
            for args in product((-3, 0, 1, 2**160), repeat=3):
                self.assertEqual(fast(args), ref(args))
