import ast
from itertools import product
import unittest

from axiom import compile_fn, emit
from bootstrap import order_cases
from src.conditions import OPS, _assume
from src.frontend import parse, parse_ir


class TransitivityTests(unittest.TestCase):
    def test_four_variable_cycles(self):
        # Join two disjoint chains, then test the closing edge in both directions.
        cases = list(order_cases())
        edges = [(0, 1), (2, 3), (1, 2), (3, 0)]
        for ops in product(OPS, repeat=4):
            order = ({}, ())
            possible = cases
            for (a, b), op in zip(edges, ops):
                order = _assume(order, a, op, b)
                possible = [v for v in possible if OPS[op](v[a], v[b])]
                self.assertEqual(order is not None, bool(possible), ops)
                if order is None:
                    break

    def check_program(self, body, count):
        src = 'fn f(a:int,b:int,c:int,d:int){' + body + '}'
        self.assertEqual(parse_ir(src), parse_ir(src, bootstrap=True))
        p = parse(src)
        module = ast.parse(emit(p, 'auto', 1024))
        fn = next(n for n in module.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        self.assertEqual(sum(isinstance(n, ast.Compare) for n in ast.walk(fn)), count)
        auto, staged = (compile_fn(p, mode) for mode in ('auto', 'staged'))
        for case in order_cases():
            args = tuple((-10**100, 0, 1, 10**100)[i] for i in case)
            self.assertEqual(auto(args), staged(args), case)

    def test_chain_across_literal_and_reversed_else(self):
        self.check_program('if a>=b {0} else if b<=c {if d<1 {'
                           'if c>=a {1} else {99}} else {2}} else {3}', 3)

    def test_strict_chain(self):
        self.check_program('if a<b {if b<c {if c<=a {99} else {1}} else {2}} else {3}', 2)

    def test_ties_and_sibling_isolation(self):
        self.check_program('if a<=b {if b<=c {if c==a {1} else {2}} else {3}}'
                           'else if a<c {4} else {5}', 4)

    def test_disequality_inside_chain(self):
        self.check_program('if b!=c {if a<=b {if b<=c {if c<=d {'
                           'if a<d {1} else {99}} else {2}} else {3}} else {4}} else {5}', 4)

    def test_equality_cycle(self):
        self.check_program('if a<=b {if b<=c {if c<=a {'
                           'if a!=b {99} else {1}} else {2}} else {3}} else {4}', 3)
