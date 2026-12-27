import subprocess
import sys
import unittest
from pathlib import Path

from axiom import compile_fn, emit, parse
from src.frontend import explain

ROOT = Path(__file__).resolve().parents[1]
TRACE = (ROOT / 'examples/trace.ax').read_text(encoding='utf-8')


def cli(*args, data=''):
    return subprocess.run([sys.executable, 'axiom.py', *args], cwd=ROOT,
                          input=data, capture_output=True, text=True)


class AnalysisTests(unittest.TestCase):
    def test_infer_both_returns(self):
        for body, result, expected in [('a.sum()', 'int', 6),
                                       ('a.sort().take(2)', '[i32]', [1, 2])]:
            plan = parse('fn f(a: [i32]) { ' + body + ' }')
            self.assertIn('result: ' + result, explain(plan, 'auto'))
            self.assertEqual(compile_fn(plan, 'auto')([3, 1, 2]), expected)
            self.assertEqual(plan, parse('fn f(a: [i32]) -> ' + result + ' { ' + body + ' }'))

    def test_return_contract(self):
        for source in ['fn f(a:[i32])->[i32]{a.sum()}',
                       'fn f(a:[i32])->int{a.sort().take(1)}',
                       'fn f(a:[i32])->i32{a.sum()}']:
            with self.assertRaisesRegex(ValueError, 'declared .* inferred'):
                parse(source)

    def test_type_flow(self):
        plan = parse('fn f(a:[i32]){a.filter(x=>x<1).map(y=>y-1).filter(z=>z>0).sum()}')
        self.assertEqual(plan.analyze(), [('filter', 'i32', 'pure'), ('map', 'int', 'pure'),
                                          ('filter', 'int', 'pure')])
        for stage, required in [('map(x=>x>0)', 'int'), ('filter(x=>x+1)', 'bool')]:
            with self.assertRaisesRegex(ValueError, f'stage 2: .* expects {required}'):
                parse('fn f(a:[i32]){a.map(y=>y+1).' + stage + '.sum()}')

    def test_io_contract(self):
        with self.assertRaisesRegex(ValueError, 'requires !io'):
            parse(TRACE.replace('!io', ''))
        plan = parse(TRACE.replace('!io', '-> int !io'))
        self.assertEqual(plan.strategy('auto'), 'staged')
        with self.assertRaisesRegex(ValueError, 'cannot fuse'):
            emit(plan, 'fused', 1024)
        pure = parse('fn f(a:[i32]) !io { a.sum() }')
        self.assertEqual(pure.strategy('auto'), 'fused')

    def test_trace_order_and_stream(self):
        for mode in ['auto', 'staged']:
            program = emit(parse(TRACE), mode, 1024)
            r = subprocess.run([sys.executable, '-I', '-c', program, '--stream'],
                               input='[1,2,3]\n[]\n[-1]\n', check=True,
                               capture_output=True, text=True)
            self.assertEqual(r.stdout, '12\n0\n-2\n')
            self.assertEqual(r.stderr, '1\n2\n3\n2\n4\n6\n-1\n-2\n')

    def test_cli_check_does_not_execute(self):
        for path, strategy in [('examples/trace.ax', 'staged'), ('examples/positive.ax', 'fused')]:
            r = cli('check', path, data='invalid json')
            self.assertEqual(r.returncode, 0)
            self.assertIn('strategy: ' + strategy, r.stdout)
            self.assertEqual(r.stderr, '')
        r = cli('check', 'examples/smallest.ax', '--mode', 'learn')
        self.assertIn('selection: learn', r.stdout)

    def test_io_rejected_before_execution(self):
        for args in [('bench', 'examples/trace.ax'), ('run', 'examples/trace.ax', '--mode', 'fused'),
                     ('check', 'examples/trace.ax', '--mode', 'fused')]:
            r = cli(*args, data='[987654321]')
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('!io', r.stderr)
            self.assertNotIn('987654321', r.stderr)
            self.assertEqual(r.stdout, '')
