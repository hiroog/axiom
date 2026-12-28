import subprocess
import sys
import unittest
from pathlib import Path

from axiom import compile_fn, parse
from src.range_report import range_report

ROOT = Path(__file__).resolve().parents[1]


def example(name):
    return parse((ROOT/'examples'/f'{name}.ax').read_text(encoding='utf8'))


def cli(*args):
    return subprocess.run([sys.executable, 'axiom.py', *args], cwd=ROOT,
                          capture_output=True, text=True)


class RangeReportTests(unittest.TestCase):
    def test_unused_extrema_do_not_change_strategy(self):
        graph = parse('fn f(n:i32){let unused=range(0,n).min(); range(0,n).sum()}')
        self.assertEqual(graph.strategy('auto'), 'closed-form')
        self.assertEqual(compile_fn(graph, 'auto')(0), 0)

    def test_constant_selections_check_length_without_lookup(self):
        from src.ranges import explain_range, lower_range
        for operation in ('min()', 'max()', 'nth(2)'):
            for window in ('', '.skip(1).take(4)'):
                graph = parse('fn f(n:i32){range(n,0,-2).filter(x=>x%3!=0)'
                              + window + '.map(x=>x*x-x*x+7).' + operation + '}')
                self.assertIn('length check only', range_report(graph, 12))
                self.assertIn('length check only', '\n'.join(explain_range(graph)))
                self.assertNotIn('def select', lower_range(graph, 'auto'))
                fast, ref = (compile_fn(graph, mode) for mode in ('auto', 'staged'))
                for n in range(-1, 20):
                    try:
                        answer = ref(n)
                    except ValueError as error:
                        with self.assertRaises(ValueError) as failure:
                            fast(n)
                        self.assertEqual(str(failure.exception), str(error))
                    else:
                        self.assertEqual(fast(n), answer)

    def test_cli_preview_and_compatibility(self):
        args = ('check', 'examples/shared_stats.ax')
        plain = cli(*args)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertNotIn('Automatic range plan', plain.stdout)
        static = cli(*args, '--explain')
        self.assertEqual(static.returncode, 0, static.stderr)
        self.assertIn('5800 for formulas, 155 per scanned item', static.stdout)
        self.assertIn('n <= 37', static.stdout)
        self.assertNotIn('Selected:', static.stdout)
        preview = cli(*args, '--input', '38', '--ir')
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn('shared rank lookup', preview.stdout)
        self.assertIn('Selected: range formulas', preview.stdout)
        # This input would raise min() on empty range if evaluated.
        empty = cli(*args, '--input', '0')
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertIn('Selected: fused loop', empty.stdout)

    def test_fusion_preview_matches_generated_code(self):
        for bounds in ('0,n', 'n+2,-20,-3', '20,n-2,-3', 'n-1,10,2'):
            graph = parse('fn f(n:i32){let xs=range('+bounds+').filter(x=>x%5!=1); '
                          'let a=xs.min(); let b=xs.max(); a+b}')
            fn = compile_fn(graph, 'auto')
            calls = []
            def tracked_range(*args):
                calls.append(len(range(*args)))
                return range(*args)
            fn.__globals__['range'] = tracked_range
            for n in (-2**31, *range(-100, 101), 2**31-1):
                calls.clear()
                try:
                    fn(n)
                except ValueError as error:
                    self.assertEqual(str(error), 'min() on empty range')
                report = range_report(graph, n)
                self.assertEqual('Selected: fused loop' in report, bool(calls), (bounds,n))
                if calls:
                    self.assertIn(f'{calls[0]} items before filtering', report)

    def test_bounded_and_fixed_plans(self):
        report = range_report(example('branched_stats'), 2**31-1)
        self.assertIn('5 matches needed', report)
        self.assertIn('6 matches needed', report)
        self.assertIn('Guaranteed minimum over 43 source items: 21', report)
        self.assertIn('Selected: fused loop for every input', report)
        graph = parse('fn f(n:i32){let xs=range(n-2,n+3).filter(x=>x%3!=0); '
                      'let a=xs.min(); let b=xs.sum(); a+b}')
        self.assertIn('Fixed source length: 5', range_report(graph))

    def test_ordered_shortcuts(self):
        for name, n, choice in [('adaptive_map', 2, 'return zero'),
                                ('adaptive_map', 32, 'sequential scan'),
                                ('adaptive_map', 33, 'range formulas'),
                                ('adaptive_sum', 1000000, 'sequential scan'),
                                ('stepped_sum', 21, 'precomputed sum'),
                                ('stepped_sum', 22, 'range formulas')]:
            self.assertIn('Selected: '+choice, range_report(example(name), n))
        self.assertIn('direct indexing', range_report(example('even_sum')))
        self.assertIn('number of retained items', range_report(example('count_threes')))

    def test_cli_invalid_requests(self):
        for args, reason in [
                (['run','examples/shared_stats.ax','--explain'], 'require check'),
                (['check','examples/shared_stats.ax','--mode','staged','--input','0'], 'auto mode'),
                (['check','examples/shared_stats.ax','--input','2147483648'], 'signed i32'),
                (['check','examples/smallest.ax','--explain'], 'i32 range')]:
            result = cli(*args)
            self.assertEqual(result.returncode, 2)
            self.assertIn(reason, result.stderr)
