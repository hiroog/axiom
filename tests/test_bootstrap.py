from itertools import product
import unittest
from unittest.mock import patch

from axiom import compile_fn
from bootstrap import COMPONENTS, compile_component
from src.frontend import parse, parse_ir
from src.lexer import symbols, tokenize


class BootstrapTests(unittest.TestCase):
    def test_fixed_point(self):
        for path, name in COMPONENTS:
            first = compile_component(name, True)
            self.assertEqual(first, compile_component(name, False))
            self.assertEqual(first.encode(), path.read_bytes())

    def test_ascii_and_longest_match(self):
        self.assertEqual(symbols(False), symbols(True))
        for a, b in product(symbols(False), repeat=2):
            src = a + b
            tokens = list(tokenize(src))
            self.assertEqual(tokens, list(tokenize(src, seed=True)))
            self.assertEqual(len(tokens), 1 if src in ('->', '=>', '==', '!=', '>=', '<=') else 2)

    def test_precedence_in_all_three_contexts(self):
        # Independent oracle: collect products before adding signed terms.
        for ops in product('+-*', repeat=3):
            expr = 'x' + ''.join(op+str(n) for op, n in zip(ops, [2, 3, 4]))
            for x in (-7, 0, 8):
                terms = [x]
                for op, n in zip(ops, [2, 3, 4]):
                    if op == '*':
                        terms[-1] *= n
                    else:
                        terms.append(n if op == '+' else -n)
                for source, data in [
                    ('fn f(x:i32){'+expr+'}', x),
                    ('fn f(a:[i32]){a.map(x=>'+expr+').sum()}', [x]),
                    ('fn f(n:i32){range(n,n+1).map(x=>'+expr+').sum()}', x),
                ]:
                    self.assertEqual(parse_ir(source), parse_ir(source, bootstrap=True))
                    self.assertEqual(compile_fn(parse(source), 'auto')(data), sum(terms), source)

    def test_parentheses_and_unary_minus(self):
        for s, expected in [('(x+2)*3', 27), ('x-2-3', 2), ('-(x-2)*-3', 15)]:
            p = parse('fn f(a:[i32]){a.map(x=>'+s+').sum()}')
            self.assertEqual(compile_fn(p, 'auto')([7]), expected)

    def test_conditional_oracle(self):
        for first, second in product(('==', '!=', '<', '<=', '>', '>='), repeat=2):
            for value in ('-2147483648', '0', '2147483647', "'}'", "'🙂'"):
                src = (f"fn f(n:i32){{if n {first} {value} {{ n - -1 }} "
                       f"else if n {second} 7 {{ if n != 9 {{ -4 }} else {{ n * n }} }} "
                       "else { n + 3 } }")
                seed = parse_ir(src, bootstrap=True)
                self.assertEqual(parse_ir(src), seed)
        # The ordinary compiler must not silently fall back to the seed parser.
        with patch('src.frontend.parse_if', side_effect=AssertionError('seed parser')):
            self.assertEqual(parse_ir(src), seed)

    def test_conditional_errors_and_contextual_names(self):
        source = "fn f(if:i32){if if > 2 {if + 1} else {if}}"
        self.assertEqual(parse_ir(source), parse_ir(source, bootstrap=True))
        for branch in ['- 2', 'n * 2 + 1', '1 2', '2147483648', 'unknown']:
            src = 'fn f(n:i32){if n>0 {1} else {' + branch + '}}'
            for seed in (False, True):
                with self.assertRaises(ValueError):
                    parse_ir(src, bootstrap=seed)
        with self.assertRaisesRegex(ValueError, '3:9: undefined name: missing'):
            parse_ir('fn f(c:i32){\n if c>0 {1}\n else { missing } }')
