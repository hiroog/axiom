import ast
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from random import Random
import unittest

from axiom import compile_fn, emit, parse
from src.frontend import parse_ir
from src.signatures import signatures


def scalar(body):
    return parse('fn f(n:i32){' + body + '}')


class ExpressionTests(unittest.TestCase):
    def test_precedence_and_dependencies(self):
        source = Path(__file__).resolve().parents[1].joinpath('examples/expressions.ax').read_text()
        graph = parse_ir(source)
        total, bonus = (dict(graph.names)[n] for n in ('total', 'bonus'))
        result = graph.values[graph.result]
        self.assertEqual((result.kind, result.inputs[0]), ('+', total))
        product = graph.values[result.inputs[1]]
        self.assertEqual((product.kind, product.inputs[1]), ('*', bonus))
        self.assertEqual(graph.values[product.inputs[0]].integer, 2)
        grouped = parse(source.replace('total + 2 * bonus', '(total + 2) * bonus'))
        for mode in ('staged', 'auto', 'fused'):
            self.assertEqual(compile_fn(graph, mode)([-2, 3, 4]), 19)
            self.assertEqual(compile_fn(grouped, mode)([-2, 3, 4]), 49)
        tree = ast.parse(emit(graph, 'auto', 1024))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        self.assertEqual(sum(isinstance(n, ast.For) for n in ast.walk(main)), 1)

    def test_order_and_signed_literals(self):
        for expr, result in [('10-3-2', 5), ('10-(3-2)', 9), ('2+3*4-1', 13),
                             ('17--2*-4', 9), ('-2147483648*2', -(2**32)),
                             ('2147483647+1', 2**31)]:
            for mode in ('auto', 'staged', 'discover'):
                self.assertEqual(compile_fn(scalar(expr), mode)(7), result)

    def test_newlines_and_parentheses(self):
        for sep in ('\n', '\r\n', '\r', ';'):
            graph = scalar('let t=n' + sep + '(t+1)*(t+1)')
            self.assertEqual(compile_fn(graph, 'auto')(3), 16)
        self.assertEqual(compile_fn(scalar('let v=(n+\n 3)*\n2\n v+1'), 'auto')(4), 15)

    def test_nested_call_with_pipeline_and_arithmetic(self):
        source = '''fn main(a:[i32]){
            let x = square(a.sum()+2)
            x-square(a.filter(v=>v>0).sum()-1)
        }
        fn square(x:int){x*x}'''
        for mode in ('auto', 'staged'):
            fn = compile_fn(parse(source), mode)
            self.assertEqual(fn([-2,3,4]), 13)

    def test_share_repeated_subexpressions(self):
        graph = parse_ir('fn f(a:[i32]){(a.sum()+1)*(a.sum()+1)}')
        self.assertEqual(sum(v.kind == 'sum' for v in graph.values), 1)
        self.assertEqual(sum(v.kind == '+' for v in graph.values), 1)
        self.assertEqual(compile_fn(graph, 'auto')([1, 3]), 25)
        logged = parse_ir('fn f(a:[i32]) !io {a.trace().sum()+a.trace().sum()}')
        self.assertEqual(sum(v.kind == 'trace' for v in logged.values), 2)

    def test_trace_order(self):
        source = 'fn main(a:[i32]) !io {a.trace().sum()+2*a.map(x=>x+1).trace().sum()}'
        trace = StringIO()
        with redirect_stderr(trace):
            self.assertEqual(compile_fn(parse(source), 'auto')([1,3]), 16)
        self.assertEqual(trace.getvalue(), '1\n3\n2\n4\n')

    def test_range_and_condition(self):
        g = scalar('let a=range(1,n+1).sum();let b=if n<0 {0} else {n}; a*(a+1)-b*2')
        for mode in ('staged','auto','discover'):
            fn = compile_fn(g, mode)
            for n in range(-8, 20):
                s = sum(range(1, n+1))
                self.assertEqual(fn(n), s*(s+1)-max(n, 0)*2)

    def test_constant_array_result(self):
        g = parse('fn f(a:[i32]){let dead=a.sum(); 6*7}')
        for mode in ('auto', 'staged'):
            self.assertEqual(compile_fn(g, mode)([]), 42)

    def test_generated_expressions(self):
        rng = Random(21)
        for _ in range(40):
            a,b,c = [rng.randint(-100,100) for _ in range(3)]
            g = scalar(f'let t=n*{a}+{b};(t-n)*({c}+n)-{a}*n')
            for mode in ('auto', 'discover'):
                fn = compile_fn(g, mode)
                for n in (-2**31, -1, 0, 1, 2**31-1):
                    self.assertEqual(fn(n), (n*a+b-n)*(c+n)-a*n)

    def test_errors_and_boundaries(self):
        for expr in ('let x=1 x', 'let x=x+1;x', 'let x=2;', 'n+','(n+1','n+()',
                     'let x=1;let x=2;x', '2147483648', '-2147483649',
                     'n+*2', '1==2', 'n 2', '('*65+'n+1'+')'*65):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                scalar(expr)
        with self.assertRaisesRegex(ValueError, '3:3: undefined name: y'):
            scalar('\r\nlet x=1\r\nx+y')
        with self.assertRaisesRegex(ValueError, 'scalar arithmetic'):
            parse('fn f(xs:[i32]){xs*2}')

    def test_body_tokens_do_not_cross_functions(self):
        bodies = {}
        source = 'fn f(n:i32){if n<0 {1} else {2}} fn main(n:i32){let x=f(n);x+1}'
        signatures(source, bodies=bodies)
        self.assertEqual([t.text for t in bodies['main']], 'let x = f ( n ) ; x + 1'.split())
        self.assertEqual(bodies['f'][-1].text, '}')
        self.assertEqual(compile_fn(parse(source), 'auto')(-1), 2)
