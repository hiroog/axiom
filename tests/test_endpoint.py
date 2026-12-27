from itertools import combinations_with_replacement, product
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from src import _endpoint
from axiom import compile_fn, emit
from bootstrap import seed_endpoint, verify_endpoints
from src.bounds import analyze_bounds
from src.frontend import parse, parse_ir, seed_signatures
from src.signatures import signatures

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'bootstrap/endpoint.ax').read_text()


class Endpoints(unittest.TestCase):
    def test_small_intervals(self):
        p = parse(SOURCE)
        direct = compile_fn(p, 'auto')
        staged = compile_fn(p, 'staged')
        for (lo, hi), a, b in product(combinations_with_replacement(range(-5, 6), 2),
                                       range(-4, 5), range(-2, 3)):
            values = [x*a+b for x in range(lo, hi+1)]
            for upper, expected in enumerate((min(values), max(values))):
                args = [lo, hi, a, b, upper]
                for fn in (direct, staged, _endpoint.main):
                    self.assertEqual(fn(args), expected, args)

    def test_integrated_and_clipped(self):
        p = parse('fn f(a:[i32]){a.map(x=>x- -2147483648).map(x=>x*-2147483648)'
                  '.map(x=>x*3).sum()}')
        with patch.object(_endpoint, 'main', wraps=_endpoint.main) as rule:
            proof = analyze_bounds(p)
            self.assertEqual(rule.call_count, 6)
        self.assertEqual(proof, analyze_bounds(p, endpoint=seed_endpoint))
        self.assertEqual(proof.steps[0].interval, (0, 2**32-1))
        self.assertEqual(proof.steps[-1].interval, (-2**63, 0))
        self.assertTrue(proof.may_fail)

    def test_negative_scale_cannot_be_ignored(self):
        with self.assertRaisesRegex(ValueError, 'endpoint mismatch'):
            verify_endpoints(lambda args: args[args[4]]*args[2]+args[3])

    def test_inline_and_argument_order(self):
        src = '''fn main(a:int, b:int){sub(sub(b,a), sub(a,b))}
                 fn sub(left:int, right:int){left-right}'''
        self.assertEqual(signatures(src), seed_signatures(src))
        self.assertEqual(parse_ir(src), parse_ir(src, bootstrap=True))
        for mode in ('auto','staged'):
            self.assertEqual(compile_fn(parse(src),mode)([3, 9]), 12)
            self.assertEqual(compile_fn(parse('fn f(a:int,b:int){b}'),mode)([2, 4]), 4)
        mixed = 'fn main(a:[i32]){sub(a.sum(),3)} fn sub(x:int,y:int){x-y}'
        self.assertEqual(compile_fn(parse(mixed),'auto')([1,2,3]), 3)

    def test_bad_arguments(self):
        for src in ['fn f(x:int,x:int){x}', 'fn f(a:int,b:i32){a}',
                    'fn f(t:str,x:int){x}', 'fn f(x:int,){x}',
                    'fn main(x:int){add(x)} fn add(x:int,y:int){x+y}',
                    'fn main(x:i32){add(x,1)} fn add(x:int,y:int){x+y}',
                    'fn main(x:int){add(x,1,2)} fn add(x:int,y:int){x+y}']:
            for seed in (False, True):
                with self.assertRaises(ValueError, msg=src):
                    parse_ir(src, bootstrap=seed)

    def test_cli_and_standalone(self):
        commands = ([sys.executable, 'axiom.py', 'run', 'bootstrap/endpoint.ax', '--stream'],
                    [sys.executable, '-I', '-c', emit(parse(SOURCE), 'auto', 1024), '--stream'])
        huge = '1' + '0'*5000
        for cmd in commands:
            rows = '[-3,7,-4,2,0]\n[-3,7,-4,2,1]\n[0,'+huge+',3,0,1]\n'
            self.assertEqual(subprocess.check_output(cmd, cwd=ROOT, input=rows, text=True),
                             '-26\n14\n3'+'0'*5000+'\n')
            for bad in ['7', '[]', '[1,2,3,4]', '[1,2,3,4,5,6]', '[0,1,true,3,4]']:
                r = subprocess.run(cmd, cwd=ROOT, input=bad, text=True, capture_output=True)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn('exactly 5 integers', r.stderr)
