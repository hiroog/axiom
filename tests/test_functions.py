import ast
from contextlib import redirect_stderr
import io
from pathlib import Path
import random
import subprocess
import sys
import unittest

from axiom import compile_fn, emit, parse
from src.frontend import parse_ir
from src.native import emit_c

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding='utf-8')


class FunctionTests(unittest.TestCase):
    def test_share_across_helpers(self):
        graph = parse_ir(read('examples/functions.ax'))
        self.assertEqual(graph.describe().count('filter('), 1)
        code = emit(graph.optimize(), 'auto', 1024)
        self.assertEqual(code, emit(parse(read('examples/shared.ax')), 'auto', 1024))
        main = next(n for n in ast.parse(code).body if isinstance(n, ast.FunctionDef))
        nodes = list(ast.walk(main))
        for kind in (ast.For, ast.Compare, ast.AugAssign):
            self.assertEqual(sum(isinstance(n, kind) for n in nodes), 1)
        self.assertFalse(any(isinstance(n, ast.Call) for n in nodes))
        rng = random.Random(16)
        for mode in ('auto', 'staged', 'fused'):
            fn = compile_fn(graph, mode)
            for k in range(40):
                xs = [rng.randint(-2**31, 2**31-1) for _ in range(k)]
                self.assertEqual(fn(xs), 3*sum(x for x in xs if x > 0))

    def test_nested_calls_scopes_and_forward_references(self):
        src = '''fn main(xs:[i32]){
            let tmp = positives(xs)
            let other = total(xs)
            square(total(tmp)) + other
        }
        fn total(tmp:[i32]){let xs=tmp.sum(); xs}
        fn square(x:int)->int{x*x}
        fn positives(xs:[i32])->[i32]{xs.filter(x=>x>0)}'''
        fn = compile_fn(parse(src), 'auto')
        self.assertEqual(fn([-8, 2, 3]), 22)

    def test_array_result_and_native_lowering(self):
        src = '''fn main(xs:[i32]){total(double(positives(xs)))}
        fn total(xs:[int]){xs.sum()}
        fn double(xs:[i32])->[int]{xs.map(y=>y*2)}
        fn positives(a:[i32]){a.filter(n=>n>0)}'''
        self.assertEqual(emit_c(parse(src)), emit_c(parse(read('examples/positive.ax'))))
        self.assertEqual(compile_fn(parse(src), 'auto')([-3, 1, 2]), 6)

    def test_range_helpers_all_modes(self):
        src = '''fn main(n:i32){square(triangle(n)) + triangle(n)}
        fn triangle(size:i32)->int{range(1,size+1).sum()}
        fn square(n:int){n*n}'''
        graph = parse_ir(src)
        self.assertEqual(graph.describe().count('sum('), 1)
        for mode in ('auto', 'staged', 'discover'):
            fn = compile_fn(graph, mode)
            for n in (-4, 0, 1, 9, 100):
                s = sum(range(1, n+1))
                self.assertEqual(fn(n), s*s+s)

    def test_trace_count_order_and_unused_calls(self):
        src = '''fn log(a:[i32]) !io {a.trace().sum()}
        fn show(a:[i32]) !io {a.map(x=>x*2).trace().sum()}
        fn main(a:[i32]) !io {let unused=log(a);show(a)+log(a)}'''
        graph = parse_ir(src)
        self.assertEqual(graph.describe().count('trace('), 3)
        output = io.StringIO()
        with redirect_stderr(output):
            self.assertEqual(compile_fn(graph.optimize(), 'auto')([1, 3]), 12)
        self.assertEqual(output.getvalue(), '1\n3\n2\n6\n1\n3\n')
        with self.assertRaisesRegex(ValueError, 'requires !io'):
            parse(src.replace('main(a:[i32]) !io', 'main(a:[i32])'))

    def test_selection_in_helper(self):
        src = '''fn smallest(a:[i32]){a.sort().take(2)}
        fn main(a:[i32]){smallest(a)}'''
        self.assertEqual(parse(src), 2)
        src = src.replace('smallest(a)', 'smallest(keep(a))')
        src += 'fn keep(xs:[i32]){xs.filter(x=>x>0)}'
        self.assertEqual(compile_fn(parse(src), 'auto')([-3, 5, 1, 2]), [1, 2])

    def test_reject_invalid_modules(self):
        for src, msg in [
            ('fn a(n:i32){a(n)}', 'recursive'),
            ('fn main(x:i32){f(x)} fn f(n:i32){main(n)}', 'recursive'),
            ('fn a(x:i32){x} fn b(x:i32){x}', 'require fn main'),
            ('fn main(x:i32){x} fn main(n:i32){n}', 'duplicate function'),
            ('fn main(x:[i32]){missing(x)}', 'undefined function'),
            ('fn main(x:[i32]){x.sum()} fn bad(x:[i32]){oops.sum()}', 'undefined name'),
            ('fn main(x:[i32]){f(x)} fn f(n:i32){range(0,n).sum()}', 'expects i32'),
            ('fn main(x:[i32]){f(x,x)} fn f(x:[i32]){x.sum()}', 'expects one'),
            ('fn main(x:[i32]){f(x)} fn f(y:[i32])->int{y}', 'declared'),
            ('fn main(x:[int]){x.sum()}', 'entry input'),
            ('fn main(n:i32){let xs=range(0,n);f(xs)} fn f(x:[int]){x.sum()}', 'range arrays'),
            ('fn main(x:[i32]){let y=x.map(x=>x*2);f(y)} fn f(x:[i32]){x.sum()}', 'expects'),
        ]:
            with self.subTest(src=src), self.assertRaisesRegex(ValueError, msg):
                parse(src)

    def test_expansion_is_bounded(self):
        src = 'fn main(x:[i32]) !io {f16(x)} fn f0(x:[i32]) !io {x.trace().sum()}'
        for i in range(1, 17):
            src += f'fn f{i}(x:[i32]) !io {{f{i-1}(x)+f{i-1}(x)}}'
        with self.assertRaisesRegex(ValueError, 'expansion exceeds'):
            parse(src)

    def test_cli(self):
        result = subprocess.check_output([sys.executable, 'axiom.py', 'run', 'examples/functions.ax',
                                          '--stream'], cwd=ROOT, text=True,
                                         input='[-2,3,4]\n[]\n')
        self.assertEqual(result, '21\n0\n')


class InlineReuseTests(unittest.TestCase):
    def test_repeated_pure_call_and_argument_order(self):
        src = '''fn sub(a:int,b:int){a-b}
        fn main(x:int,y:int){
            let alias=x
            sub(x,y)+sub(alias,y)+sub(y,x)
        }'''
        graph = parse_ir(src)
        self.assertEqual(graph, parse_ir(src, bootstrap=True))
        self.assertEqual(sum(n.kind == '-' for n in graph.values), 2)
        self.assertEqual(compile_fn(graph, 'auto')([8, 3]), 5)

    def test_caller_local_ids(self):
        src = '''fn sub(x:int){x-1}
        fn one(x:int){sub(x)+sub(x)}
        fn two(x:int){sub(x)+sub(x)+1}
        fn main(a:int,b:int){one(a)+two(b)}'''
        self.assertEqual(compile_fn(parse(src), 'auto')([7, 10]), 31)

    def test_cached_result_at_index_zero(self):
        src = 'fn identity(x:int){x} fn main(n:int){identity(n)+identity(n)}'
        self.assertEqual(compile_fn(parse(src), 'auto')(13), 26)

    def test_nested_effect_is_never_skipped(self):
        src = '''fn log(a:[i32]) !io {a.trace().sum()}
        fn wrapped(a:[i32]) !io {let unused=log(a); a.sum()}
        fn main(a:[i32]) !io {wrapped(a)+wrapped(a)}'''
        graph = parse_ir(src)
        self.assertEqual(sum(n.kind == 'trace' for n in graph.values), 2)
        output = io.StringIO()
        with redirect_stderr(output):
            self.assertEqual(compile_fn(graph.optimize(), 'auto')([2, 5]), 14)
        self.assertEqual(output.getvalue(), '2\n5\n2\n5\n')

    def test_reuse_preserves_expansion_budget(self):
        # 510 operations to build f, 256 distinct nodes per expansion.
        prefix = 'fn f(x:int){x' + '+1'*255 + '} fn main(x:int){'
        def source(n):
            return prefix + '+'.join(['f(x)']*n) + '}'
        parse_ir(source(252))
        with self.assertRaisesRegex(ValueError, 'expansion exceeds'):
            parse_ir(source(253))

    def test_bad_second_call_still_checked(self):
        src = 'fn id(x:int){x} fn main(a:[i32]){id(a.sum())+id(a)}'
        with self.assertRaisesRegex(ValueError, 'id expects int'):
            parse_ir(src)
