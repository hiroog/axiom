import ast
import operator
from pathlib import Path
import random
import subprocess
import sys
import unittest

from axiom import compile_fn, emit, parse
from src.frontend import explain, parse_ir
from src.ranges import explain_range, lower_range

ROOT = Path(__file__).resolve().parents[1]


def plan(body):
    return parse('fn f(n: i32) { ' + body + ' }')


class RangeTests(unittest.TestCase):
    def test_shared_stats_uses_one_lookup(self):
        graph = parse((ROOT/'examples/shared_stats.ax').read_text())
        self.assertIn('shared rank lookup', '\n'.join(explain_range(graph)))
        code = lower_range(graph, 'auto')
        self.assertEqual(code.count('def select'), 1)
        self.assertEqual(code.count('def prefix'), 1)
        # The short scan and the large-input formula each check once.
        self.assertEqual(code.count('raise ValueError'), 2)
        # Two cuts for the sum and one lookup for max. The left cut
        # already gives min and nth(0).
        calls = [t.func.id for t in ast.walk(ast.parse(code))
                 if isinstance(t, ast.Call) and isinstance(t.func, ast.Name)]
        self.assertEqual(sum(name.startswith('select') for name in calls), 3)
        for mode in ('auto', 'discover', 'staged'):
            fn = compile_fn(graph, mode)
            for n in (-1, 5, 6, 10, 100, 2**31-1):
                xs = [x for x in range(min(n, 200)) if x%3 and x%5 != 1][2:52]
                if xs:
                    self.assertEqual(fn(n), sum(xs)+max(xs)-min(xs)+2*xs[0]+len(xs))
                else:
                    with self.assertRaisesRegex(ValueError, r'min\(\) on empty range'):
                        fn(n)

    def test_fused_stats_dispatch(self):
        graph = parse((ROOT/'examples/shared_stats.ax').read_text())
        self.assertIn('source length <= 37 -> fused loop', '\n'.join(explain_range(graph)))
        fast, ref = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
        calls = []
        def tracked_range(*args):
            calls.append(args)
            return range(*args)
        fast.__globals__['range'] = tracked_range
        for n in (10, 37, 38, 1000, 2**31-1):
            self.assertEqual(fast(n), ref(n))
        self.assertEqual(calls, [(0, 10, 1), (0, 37, 1)])

    def test_fused_stats_bounded_map(self):
        graph = parse((ROOT/'examples/fused_stats.ax').read_text())
        code = lower_range(graph, 'auto')
        self.assertIn('bounded -> fused loop', '\n'.join(explain_range(graph)))
        self.assertNotIn('shared rank lookup', '\n'.join(explain_range(graph)))
        self.assertEqual(code.count('for x in range'), 1)
        self.assertEqual(lower_range(graph, 'staged').count('for x in range'), 5)
        self.assertEqual(sum(isinstance(t, ast.Mult) for t in ast.walk(ast.parse(code))), 1)
        self.assertNotIn('def select', code)
        fast = compile_fn(graph, 'auto')
        with self.assertRaisesRegex(ValueError, r'min\(\) on empty range'):
            fast(2)
        with self.assertRaisesRegex(ValueError, r'nth\(1\) out of range'):
            fast(3)
        for n in (5, 6, 8, 10, 2**31-1):
            ys = [x*x-6*x for x in range(min(n, 20)) if x%3][1:6]
            self.assertEqual(fast(n), sum(ys)+len(ys)+max(ys)-min(ys)+ys[1])

    def test_fused_stats_negative_stride_and_error_order(self):
        graph = plan('let xs=range(n,-7,-2).filter(x=>x%5!=0).take(9).skip(2); '
                     'let a=xs.nth(3); let b=xs.map(x=>-x).max(); '
                     'let c=xs.map(x=>x*x).sum(); let d=xs.nth(1); a+b+c+d')
        self.assertIn('fused loop', '\n'.join(explain_range(graph)))
        fast = compile_fn(graph, 'auto')
        for n in range(-15, 80):
            xs = [x for x in range(n,-7,-2) if x%5][:9][2:]
            if len(xs) <= 3:
                with self.assertRaisesRegex(ValueError, r'nth\(3\) out of range'):
                    fast(n)
            else:
                self.assertEqual(fast(n), xs[3]-min(xs)+sum(x*x for x in xs)+xs[1])

    def test_shared_ranks_across_windows_and_maps(self):
        for step in (-6, -1, 1, 4):
            stop = -190 if step < 0 else 190
            graph = plan(f'let xs=range(n,{stop},{step}).filter(x=>x%5!=2); '
                         'let ys=xs.skip(3).take(14); let zs=xs.skip(6).take(9); '
                         'let a=ys.map(x=>x*x-6*x).min(); let b=ys.map(x=>-x).max(); '
                         'let c=zs.nth(2); let d=xs.count(); let e=xs.max(); '
                         'let f=zs.count(); a+b+c+d+e+f')
            self.assertEqual(lower_range(graph, 'auto').count('def select'), 1)
            self.assertIn('3 branches, position counters = 1', '\n'.join(explain_range(graph)))
            fn = compile_fn(graph, 'auto')
            for n in range(-70, 71, 5):
                xs = [x for x in range(n,stop,step) if x%5 != 2]
                ys, zs = xs[3:17], xs[6:15]
                self.assertEqual(fn(n), min(x*x-6*x for x in ys)-min(ys)+zs[2]
                                 +len(xs)+max(xs)+len(zs))

    def test_branched_filter_and_early_stop(self):
        graph = parse((ROOT/'examples/branched_stats.ax').read_text())
        code = lower_range(graph, 'auto')
        self.assertIn('bounded -> fused loop', '\n'.join(explain_range(graph)))
        self.assertEqual(code.count('for x in range'), 1)
        self.assertEqual(code.count('x % 3'), 1)
        self.assertEqual(lower_range(graph, 'staged').count('for x in range'), 4)
        fn = compile_fn(graph, 'auto')
        visited = []
        def tracked_range(*args):
            for x in range(*args):
                self.assertLess(x, 40)
                visited.append(x)
                yield x
        fn.__globals__['range'] = tracked_range
        self.assertEqual(fn(2**31-1), 42)
        self.assertEqual(visited, list(range(11)))
        for n in range(5, 20):
            xs = [x for x in range(n) if x%3]
            ys = [x for x in xs if x%5 != 1][1:5]
            zs = [x for x in xs if x%7 != 2][:6]
            self.assertEqual(fn(n), sum(ys)+len(zs)+max(ys)+zs[1])

    def test_branch_error_order(self):
        graph = plan('let xs=range(0,n).filter(x=>x%3!=0); let ys=xs.take(2); '
                     'let zs=xs.skip(4).take(1); let a=ys.count(); let b=zs.min(); '
                     'let c=ys.nth(3); a+b+c')
        fn = compile_fn(graph, 'auto')
        with self.assertRaisesRegex(ValueError, r'min\(\) on empty range'):
            fn(3)
        with self.assertRaisesRegex(ValueError, r'nth\(3\) out of range'):
            fn(100)

    def test_branch_open_dispatch(self):
        graph = plan('let xs=range(0,n).filter(x=>x%3!=0); let ys=xs.filter(x=>x%5!=1); '
                     'let a=ys.max(); let b=xs.min(); let c=ys.sum(); a+b+c')
        self.assertIn('source length <= 25 -> fused loop', '\n'.join(explain_range(graph)))
        fast, slow = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
        calls = []
        def tracked_range(*args):
            calls.append(len(range(*args)))
            return range(*args)
        fast.__globals__['range'] = tracked_range
        for n in (10, 25, 26, 38, 1000):
            self.assertEqual(fast(n), slow(n))
        self.assertEqual(calls, [10, 25])

    def test_branch_descending_unbounded_and_empty(self):
        graph = plan('let xs=range(n,-10,-3); let ys=xs.filter(x=>x>=0).take(2); '
                     'let zs=xs.filter(x=>x%4!=2).skip(1); let a=ys.map(x=>x*x).sum(); '
                     'let b=zs.count(); let c=xs.take(0).count(); a+b+c')
        self.assertIn('fused loop', '\n'.join(explain_range(graph)))
        fast = compile_fn(graph, 'auto')
        for n in range(-20, 120):
            xs = range(n,-10,-3)
            self.assertEqual(fast(n), sum(x*x for x in [x for x in xs if x>=0][:2])
                             + len([x for x in xs if x%4 != 2][1:]))
        other = plan('let a=range(0,n).take(2).sum(); let b=range(n,0,-1).take(2).sum(); a+b')
        self.assertNotIn('fused loop', '\n'.join(explain_range(other)))

    def test_shared_checks_preserve_error_order(self):
        g = plan('let xs=range(0,n).filter(x=>x%3!=0); let a=xs.max(); '
                 'let b=xs.nth(5); let c=xs.nth(1); a+b+c')
        fn = compile_fn(g, 'auto')
        with self.assertRaisesRegex(ValueError, r'max\(\) on empty range'):
            fn(0)
        with self.assertRaisesRegex(ValueError, r'nth\(5\) out of range'):
            fn(5)
        self.assertEqual(fn(9), 8+8+2)

    def test_adaptive_slice_dispatch(self):
        graph = parse((ROOT/'examples/adaptive_sum.ax').read_text())
        report = '\n'.join(explain_range(graph))
        self.assertIn('source length <= 2 -> zero', report)
        self.assertIn('take satisfied within 48 source items or end -> staged', report)
        self.assertNotIn('while ', lower_range(graph, 'auto'))
        fn = compile_fn(graph, 'auto')
        # Instrument the generated loop, including guards at both cutoffs.
        calls = []
        def tracked_range(*args):
            calls.append(args)
            return range(*args)
        fn.__globals__['range'] = tracked_range
        for n in (-2**31, 2, 3, 10, 32, 33, 2**31-1):
            xs = [x for x in range(min(n, 60)) if x%3 != 0]
            self.assertEqual(fn(n), sum(xs[2:27]))
        self.assertEqual(calls, [(0, n, 1) for n in (3, 10, 32, 33, 2**31-1)])

    def test_cost_model_switches_at_scan_budget(self):
        for mods, limit in [((3,), 48), ((3, 5), 64), ((3, 5, 7), 96), ((3, 3), 37)]:
            filters = ''.join(f'.filter(x=>x%{m}!=0)' for m in mods)
            graph = plan('range(n+3,3,-2)' + filters + '.skip(2).take(250).sum()')
            self.assertIn(f'auto: source length <= {limit} -> staged', explain_range(graph))
            fast, slow = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
            calls = []
            def tracked_range(*args):
                calls.append(len(range(*args)))
                return range(*args)
            fast.__globals__['range'] = tracked_range
            for n in (2*limit-1, 2*limit, 2*limit+1, 1000):
                self.assertEqual(fast(n), slow(n))
            self.assertEqual(calls, [limit, limit])

    def test_take_requires_guaranteed_matches(self):
        for src in ('range(n,0,-2).filter(x=>x%2!=0)',
                    'range(0,n).filter(x=>x>200).filter(x=>x%3!=0)',
                    'range(0,n).filter(x=>x%101==0).filter(x=>x%3!=0)'):
            graph = plan(src + '.skip(1).take(2).sum()')
            self.assertNotIn('take satisfied', '\n'.join(explain_range(graph)))
            fast, slow = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
            for n in (3, 49, 1000, 1001):
                self.assertEqual(fast(n), slow(n))

    def test_bounded_take_composes_slices(self):
        graph = plan('range(n,0,-2).filter(x=>x%3!=0).filter(x=>x%5!=0)'
                     '.take(25).skip(4).take(12).sum()')
        self.assertIn('take satisfied', '\n'.join(explain_range(graph)))
        fast = compile_fn(graph, 'auto')
        for n in (0, 10, 100, 2**31-1):
            xs = [x for x in range(n, max(0, n-128), -2) if x%3 and x%5]
            self.assertEqual(fast(n), sum(xs[:25][4:][:12]))

    def test_adaptive_bounds_and_directions(self):
        for bounds in ('-3,n+7,5', '7,n-2,-3', 'n-2,8,3', 'n+7,-6,-4'):
            src = f'range({bounds})'
            for tail in ('.sum()', '.filter(x=>x%3!=1).skip(3).take(9).sum()',
                         '.filter(x=>x%3!=1).take(8).skip(3).count()'):
                graph = plan(src + tail)
                fast, slow = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
                for n in range(-190, 191):
                    self.assertEqual(fast(n), slow(n), (src, tail, n))
        graph = plan('range(-3,n+7,5).sum()')
        self.assertIn('prefix table', '\n'.join(explain_range(graph)))

    def test_map_cost_dispatch(self):
        src = 'range(0,n).filter(x=>x%3!=0).skip(2).take(250)'
        for expr, limit in [('2*x+1', 36), ('x*x', 41), ('x*x*x', 37),
                            ('x*x*x-2*x+1', 32), ('x*x-x*x+x', 48)]:
            graph = plan(f'{src}.map(x=>{expr}).sum()')
            self.assertIn(f'auto: source length <= {limit} -> staged', explain_range(graph))
            fast, slow = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
            calls = []
            def tracked_range(*args):
                calls.append(len(range(*args)))
                return range(*args)
            fast.__globals__['range'] = tracked_range
            for n in (2, 3, limit, limit+1, 1000, 2**31-1):
                self.assertEqual(fast(n), slow(n), (expr, n))
            self.assertEqual(calls, [3, limit])

    def test_scan_fuses_maps_across_skip(self):
        graph = parse((ROOT/'examples/fused_scan.ax').read_text())
        code = lower_range(graph, 'auto')
        self.assertIn('+= (2 * x + 1)', code)
        self.assertNotIn('x = ', code)
        self.assertNotIn('while ', code)
        staged = lower_range(graph, 'staged')
        self.assertIn('x = x + 7', staged)
        self.assertIn('x = 2 * x - 13', staged)
        for mode in ('auto', 'staged', 'discover'):
            fn = compile_fn(graph, mode)
            for n in (-1, 0, 3, 7, 31, 2**31-1):
                xs = [x for x in range(min(n, 60)) if x%3]
                self.assertEqual(fn(n), sum(2*x+1 for x in xs[2:10]))

    def test_scan_eliminates_identity_map(self):
        g = plan('range(0,n).filter(x=>x%3!=0).map(x=>x-9).skip(2)'
                 '.map(x=>x+9).take(8).sum()')
        self.assertIn('auto: after slicing, add x', explain_range(g))
        self.assertNotIn('x = ', lower_range(g, 'auto'))
        self.assertEqual(compile_fn(g, 'auto')(100), sum(x for x in range(4,15) if x%3))

    def test_mapped_bounded_take(self):
        graph = plan('range(n,-40,-2).filter(x=>x%3!=1).map(x=>x*x-4)'
                     '.skip(2).map(x=>x*x+1).take(8).sum()')
        self.assertIn('take satisfied', '\n'.join(explain_range(graph)))
        code = lower_range(graph, 'auto')
        self.assertLess(code.index('continue', code.index('if remaining')), code.index('x = x * x - 4'))
        self.assertIn('+= x * x + 1', code)
        fast = compile_fn(graph, 'auto')
        for n in (-2**31, -37, -26, -7, 0, 41, 2**31-1):
            xs = [x for x in range(n, max(-40, n-60), -2) if x%3 != 1]
            self.assertEqual(fast(n), sum((x*x-4)**2+1 for x in xs[2:10]))

    def test_adaptive_fallbacks(self):
        src = 'range(0,n).filter(x=>x%3!=0).skip(2)'
        for body in (src+'.count()', src+'.map(x=>x*x).count()',
                     src+'.map(x=>x*x-x*x+3).sum()', 'range(0,n).skip(2).map(x=>x*x).sum()',
                     'range(n,n+10,2).sum()', 'range(0,n).map(x=>x+1).sum()'):
            self.assertNotIn('-> staged', '\n'.join(explain_range(plan(body))))
        graph = plan(f'let xs={src}; let a=xs.count(); let b=xs.nth(0); a+b')
        with self.assertRaisesRegex(ValueError, 'out of range'):
            compile_fn(graph, 'auto')(1)

    def test_slice_length_without_rank_search(self):
        src = 'range(n,0,-2).filter(x=>x%3!=0).filter(x=>x%5!=1)'
        for suffix in ('.skip(100).take(50).count()', '.map(x=>4).skip(3).sum()'):
            graph = plan(src + suffix)
            self.assertIn('clamped count', '\n'.join(explain_range(graph)))
            tree = ast.parse(lower_range(graph, 'auto'))
            self.assertFalse(any(isinstance(t, ast.While) for t in ast.walk(tree)))
            fast, reference = (compile_fn(graph, m) for m in ('auto', 'staged'))
            for n in (-10, 0, 8, 375, 501, 900):
                self.assertEqual(fast(n), reference(n))
        self.assertEqual(compile_fn(plan(src+'.skip(100).take(50).count()'), 'auto')(10**9), 50)

    def test_shared_window_rank_bounds(self):
        for step in (-6, -1, 1, 5):
            a, b = (-700, 800) if step > 0 else (800, -700)
            src = f'range(n{a:+d},n{b:+d},{step}).filter(x=>x%4!=1).filter(x=>x%7!=3)'
            graph = plan(f'let xs={src}.skip(79).take(60); '
                         'let a=xs.sum(); let b=xs.count(); let c=xs.nth(2); a+b+c')
            fn = compile_fn(graph, 'auto')
            for n in (-2**31, -71, 0, 28, 2**31-1):
                xs = [x for x in range(n+a, n+b, step) if x%4 != 1 and x%7 != 3][79:139]
                self.assertEqual(fn(n), sum(xs)+len(xs)+xs[2])

    def test_slice_sevens(self):
        graph = parse((ROOT/'examples/slice_sevens.ax').read_text())
        self.assertIn('ranks [100, 150)', '\n'.join(explain_range(graph)))
        for mode in ('auto', 'discover', 'staged'):
            fn = compile_fn(graph, mode)
            for n in (-1, 0, 700, 706, 707, 1000, 1049, 1050, 10**9):
                self.assertEqual(fn(n), sum(range(707, min(n+1,1051), 7)))
        tree = ast.parse(lower_range(graph, 'auto'))
        self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.comprehension))
                             for t in ast.walk(tree)))

    def test_slice_order_and_overlapping_exclusions(self):
        for step in (-5, -1, 1, 3):
            stop = -45 if step < 0 else 45
            for op in ('sum', 'count', 'min', 'max', 'nth'):
                tail = 'nth(1)' if op == 'nth' else op+'()'
                graph = plan(f'range(n,{stop},{step}).filter(x=>x%3!=0).filter(x=>x%5!=1)'
                             '.take(14).skip(2).map(x=>x*x-7*x).take(7).skip(1).'+tail)
                for mode in ('auto', 'staged'):
                    fn = compile_fn(graph, mode)
                    for n in range(-49, 50, 3):
                        xs = [x for x in range(n,stop,step) if x%3 and x%5 != 1]
                        ys = [x*x-7*x for x in xs[:14][2:]][:7][1:]
                        if (op in ('min','max') and not ys) or (op == 'nth' and len(ys)<2):
                            with self.assertRaises(ValueError):
                                fn(n)
                        else:
                            expected = {'sum':sum, 'count':len, 'min':min, 'max':max,
                                        'nth':lambda values: values[1]}[op](ys)
                            self.assertEqual(fn(n), expected, (step, op, mode, n))

    def test_shared_slice_and_empty_limits(self):
        g = plan('let xs=range(n,-10,-2).filter(x=>x%3==1); let ys=xs.skip(1); '
                 'let a=xs.sum(); let b=ys.take(3).sum(); let c=ys.count(); a+b+c')
        for mode in ('auto', 'discover', 'staged'):
            fn = compile_fn(g, mode)
            for n in range(-15, 40):
                xs = [x for x in range(n,-10,-2) if x%3 == 1]
                self.assertEqual(fn(n), sum(xs)+sum(xs[1:4])+len(xs[1:]))
            for steps in ('.take(0)', '.take(2).skip(3)', '.skip(0).skip(50)'):
                self.assertEqual(compile_fn(plan('range(0,n)'+steps+'.count()'),mode)(20),0)
                with self.assertRaisesRegex(ValueError, 'out of range'):
                    compile_fn(plan('range(0,n)'+steps+'.nth(0)'),mode)(20)

    def test_slice_giant_bounds_and_invalid_arguments(self):
        g = plan('range(-2147483648,n+1).skip(2147483647).skip(2147483647).take(4).sum()')
        self.assertEqual(compile_fn(g, 'auto')(2**31-1), 2**32-3)
        for stage in ('skip(-1)', 'skip(n)', 'take()', 'take(2147483648)', 'take(1,2)',
                      'skip(1).filter(x=>x>0)', 'take(1).filter(x=>x%2==1)'):
            with self.assertRaises(ValueError):
                plan(f'range(1,n).{stage}.sum()')
        with self.assertRaises(ValueError):
            plan('range(1,n).take(5)')

    def test_nth_multiple_and_boundaries(self):
        graph = parse((ROOT/'examples/nth_seven.ax').read_text())
        self.assertIn('nth(100)', explain_range(graph)[0])
        for mode in ('auto', 'discover', 'staged'):
            fn = compile_fn(graph, mode)
            for n in (-1, 0, 7, 706):
                with self.assertRaisesRegex(ValueError, 'out of range'):
                    fn(n)
            self.assertEqual(fn(707), 707)
            self.assertEqual(fn(10**9), 707)
        tree = ast.parse(lower_range(graph, 'auto'))
        self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.comprehension))
                             for t in ast.walk(tree)))

    def test_nth_filtered_order_and_maps(self):
        for step in (-5, -2, 1, 4):
            stop = -35 if step < 0 else 35
            for rank in (0, 1, 4, 12):
                g = plan(f'range(n,{stop},{step}).filter(x=>x%3!=1).filter(x=>x%5!=0)'
                         f'.filter(x=>x>=-25).map(x=>x*x*x-5*x).nth({rank})')
                for mode in ('auto', 'staged', 'discover'):
                    fn = compile_fn(g, mode)
                    for n in range(-37, 38, 3):
                        xs = [x**3-5*x for x in range(n, stop, step)
                              if x%3 != 1 and x%5 != 0 and x >= -25]
                        if rank < len(xs):
                            self.assertEqual(fn(n), xs[rank], (n, step, rank))
                        else:
                            with self.assertRaisesRegex(ValueError, 'out of range'):
                                fn(n)

    def test_nth_shared_and_descending(self):
        g = plan('let xs=range(n,0,-3).filter(x=>x%2==0).map(x=>0-x); '
                 'let a=xs.nth(0); let b=xs.nth(1); let c=xs.count(); a-b+c')
        for mode in ('auto', 'staged'):
            fn = compile_fn(g, mode)
            for n in range(12, 50):
                xs = [-x for x in range(n, 0, -3) if x%2 == 0]
                self.assertEqual(fn(n), xs[0]-xs[1]+len(xs))

    def test_nth_large_rank_and_invalid_index(self):
        g = plan('range(-2147483648,n).nth(2147483647)')
        self.assertEqual(compile_fn(g, 'auto')(0), -1)
        for expr in ('range(1,n).filter(x=>x%2==0).filter(x=>x%2!=0).nth(0)',
                     'range(1,n).map(x=>4).nth(10)'):
            for mode in ('auto', 'staged'):
                with self.assertRaisesRegex(ValueError, 'out of range'):
                    compile_fn(plan(expr), mode)(10)
        for index in ('', 'n', '-1', '1,2', '2147483648'):
            with self.assertRaises(ValueError):
                plan(f'range(0,n).nth({index})')
        with self.assertRaises(ValueError):
            parse('fn f(xs:[i32]){xs.nth(0)}')

    def test_largest_multiple_no_loop(self):
        graph = parse((ROOT/'examples/max_seven.ax').read_text())
        for mode in ('auto', 'discover'):
            fn = compile_fn(graph, mode)
            for n in (7, 8, 13, 14, 10**9, 2**31-1):
                self.assertEqual(fn(n), n - n%7)
            for n in (-2**31, 0, 6):
                with self.assertRaisesRegex(ValueError, 'empty range'):
                    fn(n)
        tree = ast.parse(lower_range(graph, 'auto'))
        self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.comprehension))
                             for t in ast.walk(tree)))

    def test_extrema_exclusions_and_vertex(self):
        for step in (-6, -1, 3, 5):
            stop = -27 if step < 0 else 27
            for expr, transform in [('0-x', lambda x: -x), ('x*x-3*x', lambda x: x*x-3*x),
                                    ('2-x*x', lambda x: 2-x*x), ('4', lambda x: 4)]:
                for kind, reduce in [('min', min), ('max', max)]:
                    g = plan(f'range(n,{stop},{step}).filter(x=>x%4!=1).filter(x=>x%3!=0)'
                             f'.filter(x=>x!=-1).map(x=>{expr}).{kind}()')
                    for mode in ('auto', 'staged'):
                        fn = compile_fn(g, mode)
                        for n in range(-30, 31):
                            xs = [transform(x) for x in range(n,stop,step)
                                  if x%4 != 1 and x%3 and x != -1]
                            if xs:
                                self.assertEqual(fn(n), reduce(xs), (step, expr, kind, n))
                            else:
                                with self.assertRaisesRegex(ValueError, 'empty range'):
                                    fn(n)

    def test_shared_extrema_and_count(self):
        g = plan('let xs=range(n+5,n-10,-2).filter(x=>x%3==1); '
                 'let a=xs.max(); let b=xs.min(); let c=xs.count(); a-b+c')
        for mode in ('auto', 'discover', 'staged'):
            fn = compile_fn(g, mode)
            for n in (-2**31, -7, 0, 8, 2**31-1):
                xs = [x for x in range(n+5,n-10,-2) if x%3==1]
                self.assertEqual(fn(n), max(xs)-min(xs)+len(xs))

    def test_extrema_large_and_empty(self):
        for kind in ('min', 'max'):
            g = plan(f'range(n-2147483648,n+2147483647).filter(x=>x%2!=0).{kind}()')
            fn = compile_fn(g, 'auto')
            for n in (-2**31, 2**31-1):
                edge = n-2**31 if kind == 'min' else n+2**31-2
                self.assertEqual(fn(n), edge if edge%2 else edge+(1 if kind=='min' else -1))
            for body in ('range(1,1)', 'range(0,n).filter(x=>x%2==0).filter(x=>x%2!=0)'):
                g = plan(body+f'.{kind}()')
                for mode in ('auto', 'staged'):
                    with self.assertRaisesRegex(ValueError, 'empty range'):
                        compile_fn(g, mode)(9)

    def test_extrema_degree_limit_and_validation(self):
        g = plan('range(1,n).map(x=>x*x*x).max()')
        with self.assertRaisesRegex(ValueError, 'staged'):
            compile_fn(g, 'auto')
        self.assertEqual(compile_fn(g, 'staged')(5), 64)
        for body in ('range(1,n).min(1)', 'range(1,n).max().count()', 'n.max()'):
            with self.assertRaises(ValueError):
                plan(body)

    def test_empty_extreme_stream_record(self):
        cmd = [sys.executable, 'axiom.py']
        path = 'examples/max_seven.ax'
        code = subprocess.check_output(cmd+['build', path], cwd=ROOT, text=True)
        for run in (cmd+['run', path], [sys.executable, '-I', '-c', code]):
            result = subprocess.run(run+['--stream'], input='15\n1000000000\n6\n',
                                    cwd=ROOT, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '14\n999999994\n')
            self.assertIn('record 3: max() on empty range', result.stderr)

    def test_count_threes_no_loop(self):
        graph = parse((ROOT/'examples/count_threes.ax').read_text())
        self.assertIn('15*k', explain_range(graph)[0])
        for mode in ('auto', 'discover'):
            fn = compile_fn(graph, mode)
            for n in (-2**31, -1, 0, 2, 3, 14, 15, 16, 10**9, 2**31-1):
                end = max(0, n)
                self.assertEqual(fn(n), end//3 - end//15)
        tree = ast.parse(lower_range(graph, 'auto'))
        self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.Mod, ast.comprehension))
                             for t in ast.walk(tree)))

    def test_count_exact_and_empty(self):
        graph = plan('range(-2147483648,n+1).count()')
        for mode in ('auto', 'discover'):
            fn = compile_fn(graph, mode)
            self.assertEqual(fn(2**31-1), 2**32)
            self.assertEqual(fn(-2**31), 1)
        empty = plan('range(0,n).filter(x=>x%2==0).filter(x=>x%2!=0).count()')
        self.assertEqual(compile_fn(empty, 'auto')(10**9), 0)

    def test_count_with_overlaps_and_steps(self):
        for step in (-6, -3, -1, 1, 2, 5):
            stop = -30 if step < 0 else 30
            graph = plan(f'range(n,{stop},{step}).filter(x=>x%2!=0).filter(x=>x%3!=0)'
                         '.filter(x=>x!=-5).filter(x=>x<=20).count()')
            fast, slow = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
            for n in range(-35, 36):
                expected = sum(1 for x in range(n,stop,step) if x%2 and x%3 and x != -5 and x <= 20)
                self.assertEqual(fast(n), expected)
                self.assertEqual(slow(n), expected)

    def test_count_skips_unused_maps(self):
        # The composed polynomial exceeds the sum optimizer's degree budget.
        graph = plan('range(-3,n)' + '.map(x=>x*x)'*6 + '.count()')
        self.assertEqual(compile_fn(graph, 'auto')(10**9), 10**9+3)
        self.assertEqual(compile_fn(graph, 'staged')(5), 8)
        self.assertNotIn('*', lower_range(graph, 'auto'))

    def test_shared_count_and_sum(self):
        graph = plan('let xs=range(n,-12,-3).filter(x=>x%5!=2).map(x=>x*x); '
                     'let a=xs.count(); let b=xs.sum(); a+b')
        for mode in ('auto', 'staged', 'discover'):
            fn = compile_fn(graph, mode)
            for n in range(-15, 36):
                xs = [x*x for x in range(n,-12,-3) if x%5 != 2]
                self.assertEqual(fn(n), len(xs)+sum(xs))

    def test_count_validation(self):
        for body in ('range(0,n).count(1)', 'range(0,n).count().sum()', 'n.count()'):
            with self.assertRaises(ValueError):
                plan(body)
        with self.assertRaises(ValueError):
            parse('fn f(xs:[i32]){xs.count()}')

    def test_stepped_examples_no_loop(self):
        for name, step in [('stepped_sum', 5), ('countdown', -1)]:
            graph = parse((ROOT/f'examples/{name}.ax').read_text())
            self.assertIn(f', {step})', graph.describe())
            for mode in ('auto', 'discover'):
                fast = compile_fn(graph, mode)
                for n in (-2**31, 0, 1, 2, 5, 6, 7, 10**9, 2**31-1):
                    count = max(0, (n+3)//5) if step == 5 else max(0, n)
                    expected = count*(2+5*(count-1))//2 if step == 5 else count*(count+1)//2
                    self.assertEqual(fast(n), expected)
            tree = ast.parse(lower_range(graph, 'auto'))
            self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.comprehension))
                                 for t in ast.walk(tree)))

    def test_stepped_residue_and_exclusions(self):
        for step in (-12, -6, -5, -1, 1, 4, 6, 9):
            end = -35 if step < 0 else 35
            g = plan(f'range(n+2,{end},{step}).filter(x=>x%4==1).filter(x=>x%3!=0)'
                     '.filter(x=>x>=-23).filter(x=>x!=5).map(x=>x*x*x-2*x+3).sum()')
            fast, slow = (compile_fn(g, m) for m in ('auto', 'staged'))
            for n in range(-41, 42):
                expected = sum(x**3-2*x+3 for x in range(n+2, end, step)
                               if x%4 == 1 and x%3 != 0 and x >= -23 and x != 5)
                self.assertEqual(fast(n), expected, (n, step))
                self.assertEqual(slow(n), expected)

    def test_stepped_extreme_bounds(self):
        for step in (-2**31, -7, 7, 2**31-1):
            offset = 12 if step < 0 else -12
            g = plan(f'range(n{offset:+d},n,{step}).map(x=>x*x).sum()')
            for mode in ('auto', 'staged'):
                fn = compile_fn(g, mode)
                for n in (-2**31, -1, 0, 2**31-1):
                    self.assertEqual(fn(n), sum(x*x for x in range(n+offset,n,step)))

    def test_stride_participates_in_sharing(self):
        graph = plan('let xs=range(n,-10,-3); let a=xs.sum(); '
                     'let b=xs.filter(x=>x%2==0).sum(); let c=range(n,-10,-2).sum(); a+b-c')
        for mode in ('auto', 'staged'):
            fn = compile_fn(graph, mode)
            for n in range(-12, 25):
                xs = range(n,-10,-3)
                self.assertEqual(fn(n), sum(xs)+sum(x for x in xs if x%2==0)-sum(range(n,-10,-2)))

    def test_exclude_threes_no_loop(self):
        graph = parse((ROOT/'examples/exclude_threes.ax').read_text())
        for mode in ('auto', 'discover'):
            fast = compile_fn(graph, mode)
            for n in (-2**31, -1, 0, 1, 2, 3, 4, 10**9, 2**31-1):
                end = max(0, n)
                m = end//3
                self.assertEqual(fast(n), (end*(end+1) - 3*m*(m+1))//2)
        tree = ast.parse(lower_range(graph, 'auto'))
        self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.Mod, ast.comprehension))
                             for t in ast.walk(tree)))

    def test_overlapping_exclusions(self):
        graph = plan('range(-40,n).filter(x=>x%2!=0).filter(x=>x%3!=0)'
                     '.filter(x=>x%2!=0).map(x=>x*x+1).sum()')
        self.assertIn('6*k', explain_range(graph)[0])
        for mode in ('auto', 'staged', 'discover'):
            fn = compile_fn(graph, mode)
            for n in range(-42, 43):
                self.assertEqual(fn(n), sum(x*x+1 for x in range(-40,n) if x%2 and x%3))

    def test_shared_exclusions(self):
        graph = plan('let xs=range(-20,n).filter(x=>x%4!=1); '
                     'let ys=xs.filter(x=>x>=-12).filter(x=>x%6==3).filter(x=>x!=-9); '
                     'let a=xs.sum(); let b=ys.map(x=>x*x).sum(); '
                     'let c=ys.map(x=>x+2).sum(); a+b-c')
        for mode in ('auto', 'staged'):
            fn = compile_fn(graph, mode)
            for n in range(-22, 46):
                xs = [x for x in range(-20,n) if x%4 != 1]
                ys = [x for x in xs if x >= -12 and x%6 == 3 and x != -9]
                self.assertEqual(fn(n), sum(xs)+sum(x*x-x-2 for x in ys))

    def test_exclude_literal_and_contradiction(self):
        for condition in ('x%3==1', 'x==1'):
            g = plan(f'range(0,n).filter(x=>{condition}).filter(x=>{condition.replace("==", "!=")}).sum()')
            self.assertEqual(compile_fn(g, 'auto')(10**9), 0)
        g = plan('range(-3,n).filter(x=>x!=0).filter(x=>x!=-1).map(x=>x+1).sum()')
        for n in range(-5, 5):
            self.assertEqual(compile_fn(g, 'auto')(n), sum(x+1 for x in range(-3,n) if x not in (0,-1)))

    def test_exclusion_budget(self):
        stages = ''.join(f'.filter(x=>x%{m}!=0)' for m in (2,3,5,7,11,13,17))
        graph = plan('range(1,n)'+stages+'.sum()')
        with self.assertRaisesRegex(ValueError, '64 series'):
            compile_fn(graph, 'auto')
        self.assertEqual(compile_fn(graph, 'staged')(20), 20)

    def test_multiples_of_six(self):
        graph = parse((ROOT/'examples/multiples_of_six.ax').read_text())
        self.assertIn('6*k', explain_range(graph)[0])
        for mode in ('auto', 'discover'):
            fn = compile_fn(graph, mode)
            for n in (-2**31, -1, 0, 5, 6, 7, 12, 10**9, 2**31-1):
                count = max(0, n//6)
                self.assertEqual(fn(n), 3*count*(count+1))
        tree = ast.parse(lower_range(graph, 'auto'))
        self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.Mod, ast.comprehension))
                             for t in ast.walk(tree)))

    def test_combined_residues(self):
        for a, b in ((1, 3), (2, 3), (4, 6), (6, 4), (4, 4), (8, 4)):
            for r in range(a):
                for s in range(b):
                    graph = plan(f'range(-24,n).filter(x=>x%{a}=={r})'
                                 f'.filter(y=>y%{b}=={s}).map(t=>t*t+1).sum()')
                    fast, slow = (compile_fn(graph, m) for m in ('auto', 'staged'))
                    for n in (-25, -24, -17, -1, 0, 1, 12, 25):
                        expected = sum(x*x+1 for x in range(-24,n) if x%a == r and x%b == s)
                        self.assertEqual(fast(n), expected, (a, b, r, s, n))
                        self.assertEqual(slow(n), expected)

    def test_incompatible_residues_fold_to_zero(self):
        graph = plan('range(-10,n).filter(x=>x%4==1).filter(x=>x%6==2)'
                     '.filter(x=>x%5==0).map(x=>x+1).sum()')
        self.assertIn('empty intersection', explain_range(graph)[0])
        self.assertEqual(lower_range(graph, 'auto').strip(), 'def main(data):\n    return 0')
        self.assertEqual(compile_fn(graph, 'auto')(2**31-1), 0)

    def test_shared_chain_with_clips(self):
        graph = plan('let xs=range(-12,n).filter(x=>x%2==0); '
                     'let a=xs.sum(); let b=xs.filter(x=>x>0).filter(x=>x%3==1)'
                     '.filter(x=>x%5==4).filter(x=>x<=70).sum(); a+b')
        for mode in ('auto', 'staged'):
            fn = compile_fn(graph, mode)
            for n in range(-15, 100):
                xs = range(-12, n, 2)
                self.assertEqual(fn(n), sum(xs)+sum(x for x in xs if 0 < x <= 70 and x%30 == 4))

    def test_large_period_keeps_negative_candidate(self):
        graph = plan('range(-10,n).filter(x=>x%2147483647==2147483646)'
                     '.filter(x=>x%2147483646==2147483645).filter(x=>x%3==2).sum()')
        for mode in ('auto', 'staged'):
            fn = compile_fn(graph, mode)
            self.assertEqual(fn(-1), 0)
            self.assertEqual(fn(0), -1)
            self.assertEqual(fn(10), -1)

    def test_above_100_no_loop(self):
        graph = parse((ROOT/'examples/above_100.ax').read_text())
        for mode in ('auto', 'discover'):
            fast = compile_fn(graph, mode)
            for n in (-2**31, 0, 99, 100, 101, 102, 10**9, 2**31-1):
                self.assertEqual(fast(n), n*(n+1)//2 - 5050 if n > 100 else 0)
            code = ast.parse(emit(graph, mode, 1024))
            main = next(t for t in code.body if isinstance(t, ast.FunctionDef) and t.name == 'main')
            self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.comprehension))
                                 for t in ast.walk(main)))

    def test_bounds_before_and_after_residue(self):
        predicates = {'<': operator.lt, '<=': operator.le, '>': operator.gt,
                      '>=': operator.ge, '==': operator.eq}
        residue = '.filter(t=>t%3==1)'
        for op, compare in predicates.items():
            for limit in (-5, -3, 0, 1, 4):
                clip = f'.filter(x=>x{op}{limit})'
                for stages in (clip, clip+residue, residue+clip):
                    graph = plan('range(n-7,n+3)'+stages+'.map(x=>x*x+1).sum()')
                    fast, slow = (compile_fn(graph, m) for m in ('auto', 'staged'))
                    for n in range(-10, 13):
                        expected = sum(x*x+1 for x in range(n-7, n+3)
                                       if compare(x, limit) and (stages == clip or x%3 == 1))
                        self.assertEqual(fast(n), expected, (n, stages))
                        self.assertEqual(slow(n), expected, (n, stages))

    def test_shared_and_disjoint_bounds(self):
        graph = plan('let xs=range(0,n); let ys=xs.filter(x=>x>0); '
                     'let a=ys.filter(x=>x<=5).sum(); let b=ys.filter(x=>x<0).sum(); '
                     'let c=xs.filter(x=>x>=5).sum(); a+b+c')
        for mode in ('auto', 'staged'):
            fn = compile_fn(graph, mode)
            for n in range(-2, 12):
                self.assertEqual(fn(n), sum(range(n)) + (5 if n > 5 else 0))

    def test_bounds_at_i32_edges(self):
        for op, n, expected in [('>', 2**31-1, 2**31), ('<', -2**31, -2**31-1)]:
            graph = plan(f'range(n-1,n+2).filter(x=>x{op}{n}).sum()')
            for mode in ('auto', 'staged'):
                self.assertEqual(compile_fn(graph, mode)(n), expected)

    def test_even_sum_no_loop(self):
        graph = parse((ROOT/'examples/even_sum.ax').read_text())
        for mode in ('auto', 'discover'):
            fast = compile_fn(graph, mode)
            for n in (-2**31, -1, 0, 1, 2, 3, 10**9, 2**31-1):
                m = max(0, n//2)
                self.assertEqual(fast(n), m*(m+1))
            code = ast.parse(emit(graph, mode, 1024))
            main = next(t for t in code.body if isinstance(t, ast.FunctionDef) and t.name == 'main')
            self.assertFalse(any(isinstance(t, (ast.For, ast.While, ast.comprehension))
                                 for t in ast.walk(main)))

    def test_residue_signed_bounds_and_maps(self):
        for m in range(1, 9):
            for r in range(m):
                graph = plan(f'range(-18,n).filter(t=>t%{m}=={r})'
                             '.map(x=>x*x-2*x+3).sum()')
                fast, slow = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
                for n in range(-21, 22):
                    expected = sum(x*x-2*x+3 for x in range(-18, n) if x % m == r)
                    self.assertEqual(fast(n), expected)
                    self.assertEqual(slow(n), expected)

    def test_shared_residues(self):
        graph = plan('let xs=range(n-5,n+7); let ys=xs.filter(x=>x%3==1); '
                     'let a=ys.sum(); let b=ys.map(x=>x*2).sum(); '
                     'let c=xs.filter(x=>x%3==2).sum(); let d=xs.sum(); a+b-c+d')
        for mode in ('auto', 'staged'):
            fn = compile_fn(graph, mode)
            for n in (-2**31, -5, 0, 8, 2**31-1):
                xs = range(n-5, n+7)
                self.assertEqual(fn(n), sum(x*(1,4,0)[x%3] for x in xs))

    def test_invalid_residue_filters(self):
        for predicate in ('x%0==0', 'x%2==2', 'x%2==-1', 'x%-1==0', 'x%2147483648==0',
                          'y%2==0', 'x%n==0', 'x%2!=2', 'x%2==n'):
            with self.assertRaises(ValueError, msg=predicate):
                plan('range(0,n).filter(x=>'+predicate+').sum()')
        with self.assertRaises(ValueError):
            plan('range(0,n).map(x=>x+1).filter(x=>x%2==0).sum()')

    def test_billion_and_i32_boundaries(self):
        source = (ROOT/'examples/triangular.ax').read_text()
        fn = compile_fn(parse(source), 'auto')
        for n, result in [(-2**31, 0), (-1, 0), (0, 0), (1, 1), (10, 55),
                          (10**9, 500000000500000000),
                          (2**31-1, 2305843008139952128)]:
            self.assertEqual(fn(n), result)

    def test_signed_bounds(self):
        for lo in range(-6, 7):
            for hi in range(-6, 7):
                graph = plan(f'range({lo}, {hi}).sum()')
                self.assertEqual(compile_fn(graph, 'auto')(0), sum(range(lo, hi)))
        fn = compile_fn(plan('let arg=n; range(arg-4, n + 3).sum()'), 'auto')
        for n in (-2**31, 0, 2**31-1):
            self.assertEqual(fn(n), sum(range(n-4, n+3)))

    def test_affine_random(self):
        rng = random.Random(9)
        for _ in range(80):
            lo, k, m, b = (rng.randint(-15, 15) for _ in range(4))
            graph = plan(f'range({lo}, n).map(x=>x+{k}).map(t=>t*{m}).map(y=>y-{b}).sum()')
            a, s = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
            for n in (-12, -1, 0, 12, 25):
                expected = sum((x+k)*m-b for x in range(lo, n))
                self.assertEqual(a(n), expected)
                self.assertEqual(s(n), expected)

    def test_shared_no_loops(self):
        graph = parse_ir((ROOT/'examples/range_shared.ax').read_text())
        self.assertIn('range(', graph.describe())
        self.assertIn('closed-form', explain(graph, 'auto'))
        code = emit(graph, 'auto', 1024)
        fn = next(n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef))
        self.assertFalse(any(isinstance(n, (ast.For, ast.While, ast.comprehension))
                             for n in ast.walk(fn)))
        self.assertIn('5 * s1', code)
        self.assertEqual(compile_fn(graph, 'auto')(10**9), 2500000002500000000)

    def test_independent_ranges(self):
        graph = plan('''let xs = range(n, 8)
                        let a = xs.map(x=>x+2).sum()
                        let b = xs.map(x=>x*3).sum()
                        let c = a - b
                        let d = range(-4,n).sum()
                        c*d''')
        for n in range(-10, 12):
            expected = sum(2-2*x for x in range(n,8))*sum(range(-4,n))
            self.assertEqual(compile_fn(graph, 'auto')(n), expected)

    def test_reject_invalid_ranges(self):
        for expr in ['range(0,missing).sum()', 'range(0,n,0).sum()', 'range(1,2)',
                     'range(0,n,n).sum()', 'range(0,n,2147483648).sum()',
                     'range(0,n,-2147483649).sum()', 'range(0,n,2,3).sum()',
                     'range(0,n).filter(x=>x!=n).sum()', 'range(0,n).sort().take(1)',
                     'range(0,n).filter(x=>x>2147483648).sum()',
                     'range(0,n).map(x=>x*x).filter(x=>x>0).sum()',
                     'range(0,2147483648).sum()', 'let xs=range(0,n);range(0,xs).sum()']:
            with self.assertRaises(ValueError, msg=expr):
                plan(expr)
        with self.assertRaises(ValueError):
            parse('fn f(n:i32) !io {range(1,n).trace().sum()}')
        with self.assertRaises(ValueError):
            parse('fn f(n:[i32]) {range(1,n).sum()}')

    def test_run_and_standalone(self):
        cmd = [sys.executable, 'axiom.py']
        source = subprocess.check_output(cmd+['build','examples/triangular.ax'], text=True, cwd=ROOT)
        for run in (cmd+['run','examples/triangular.ax'], [sys.executable,'-I','-c',source]):
            for invalid in ['true', '[]', '1.5', '2147483648', '-2147483649']:
                result = subprocess.run(run+['--stream'], cwd=ROOT, text=True,
                                        input='10\n-1\n'+invalid+'\n', capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '55\n0\n')
                self.assertIn('record 3', result.stderr)
