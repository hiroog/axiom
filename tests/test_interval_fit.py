import ast
import inspect
from itertools import product
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from src import _interval_fit
from axiom import compile_fn, discover_plan, emit
from bootstrap import order_cases, order_only, seed_fit
from src.bounds import MAX, MIN, Fit, analyze_bounds, explain_bounds
from src.conditions import OPS
from src.frontend import parse, parse_ir
from src.native import build_native, emit_c, kernel


class OrderTests(unittest.TestCase):
    def test_all_orders_and_wide_values(self):
        cases = list(order_cases())
        self.assertEqual(len(cases), 75)
        p = parse(Path(__file__).resolve().parents[1].joinpath('bootstrap/interval_fit.ax').read_text())
        staged = compile_fn(p, 'staged')
        for case in cases:
            wide = tuple((-10**80, MIN, MAX, 10**80)[x] for x in case)
            self.assertEqual(_interval_fit.main(wide), seed_fit(case))
            self.assertEqual(staged(wide), seed_fit(case))
        for case in product([MIN-1, MIN, MIN+1, -1, 0, 1, MAX-1, MAX, MAX+1], repeat=2):
            args = case + (MIN, MAX)
            self.assertEqual(_interval_fit.main(args), seed_fit(args))

    def test_certificate_rejects_non_order_inputs(self):
        source = inspect.getsource(_interval_fit.main)
        self.assertTrue(order_only(source))
        for rhs in ['3', 'data[1]+1', 'data[4]', 'abs(data[1])']:
            self.assertFalse(order_only(source.replace('data[1]', rhs)))

    def test_reversed_comparisons(self):
        for op, rev in product(OPS, repeat=2):
            src = ('fn f(a:int,b:int){if a '+op+' b { if b '+rev+
                   ' a {1} else {2} } else { if b '+rev+' a {3} else {4} }}')
            self.assertEqual(parse_ir(src), parse_ir(src, bootstrap=True))
            p = parse(src)
            for mode in ('auto', 'staged'):
                f = compile_fn(p, mode)
                for a,b in product((-10**50,0,10**50), repeat=2):
                    expected = (1 if OPS[op](a,b) else 3) + int(not OPS[rev](b,a))
                    self.assertEqual(f([a,b]), expected)
        p = parse('fn f(a:int,b:int){if a<b {if b<=a {99} else {1}} else {2}}')
        main = ast.parse(emit(p, 'auto', 1024)).body
        fn = next(x for x in main if isinstance(x, ast.FunctionDef))
        self.assertEqual(sum(isinstance(t, ast.Compare) for t in ast.walk(fn)), 1)

    def test_alias_and_independent_pairs(self):
        p = parse('fn f(a:int,b:int,c:int){let z=a; if a==z {if a<b {if c>b {7} else {8}} else {9}} else {10}}')
        fn = compile_fn(p, 'auto')
        self.assertEqual([fn(xs) for xs in ([1,2,3],[1,2,0],[3,2,1])], [7,8,9])
        p = parse('fn f(a:[i32]){let s=a.sum();let t=a.filter(x=>x>=0).sum();if s<t {s} else {t}}')
        self.assertEqual(compile_fn(p, 'auto')([-5,2]), -3)

    def test_invalid_and_discovery_fallback(self):
        for rhs in ['missing','a']:
            for seed in (False, True):
                with self.assertRaises(ValueError):
                    parse_ir('fn f(a:[i32]){let s=a.sum();if s<'+rhs+' {1} else {0}}', bootstrap=seed)
        p = parse('fn f(n:i32){let t=n*n; if n<t {1} else {0}}')
        self.assertIn('computed value', discover_plan(p).fallback)
        self.assertEqual(compile_fn(p, 'discover')(-2), 1)

    def test_sticky_overflow_and_guard(self):
        p = parse('fn f(a:[i32]){a.map(x=>x*-2147483648).map(x=>x*-2147483648).map(x=>x*0).sum()}')
        with patch.object(_interval_fit, 'main', wraps=_interval_fit.main) as rule:
            proof = analyze_bounds(p)
            self.assertEqual(rule.call_count, 3)
        self.assertTrue(proof.may_fail)
        self.assertEqual(proof.bound, 0)
        self.assertNotIn('parallel for', kernel(p,parallel=True))
        self.assertIn('partial', '\n'.join(explain_bounds(p)))
        with self.assertRaisesRegex(ValueError, 'invalid interval'):
            analyze_bounds(p, fit=lambda _: Fit.INVALID)

    @unittest.skipUnless(shutil.which('cc'), 'requires cc')
    def test_outside_interval_replays(self):
        p = parse('fn f(a:[i32]){a.filter(x=>x==3).map(x=>x*-2147483648).map(x=>x*-2147483648).sum()}')
        self.assertIsNone(analyze_bounds(p).steps[-1].interval)
        self.assertIn('outside', '\n'.join(explain_bounds(p)))
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp)/'sum'
            build_native(emit_c(p), exe)
            out = subprocess.check_output([exe, '--stream'], input='[2]\n[3,3]\n', text=True)
            self.assertEqual(out.splitlines(), ['0', str(6 * 2**62)])
