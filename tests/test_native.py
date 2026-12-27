import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

from axiom import compile_fn, parse
from src.native import build_native, emit_c

ROOT = Path(__file__).resolve().parents[1]


def reduction(stages):
    return parse('fn f(a: [i32]) { a' + stages + '.sum() }')


class NativeChecks(unittest.TestCase):
    def test_reject_unsupported(self):
        for plan, mode in [(10, 'auto'), (reduction(''), 'staged'),
                           (parse((ROOT/'examples/trace.ax').read_text()), 'auto')]:
            with self.assertRaises(ValueError):
                emit_c(plan, mode)

    def test_c_cli(self):
        result = subprocess.run([sys.executable, 'axiom.py', 'build', 'examples/positive.ax',
                                 '--target', 'c'], cwd=ROOT, check=True,
                                text=True, capture_output=True)
        self.assertIn('int axiom_sum(', result.stdout)
        self.assertIn('int main(int argc, char **argv)', result.stdout)


@unittest.skipUnless(shutil.which('cc'), 'requires cc')
class NativeExecution(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def compile(self, plan, name='program'):
        target = self.folder / name
        build_native(emit_c(plan), target)
        return target

    def invoke(self, target, data):
        return subprocess.run([str(target)], input=data, text=True, capture_output=True,
                              timeout=5)

    def test_build_cli(self):
        target = self.folder / 'native example'
        subprocess.run([sys.executable, 'axiom.py', 'build', 'examples/positive.ax',
                        '--target', 'native', '-o', str(target)], cwd=ROOT, check=True)
        self.assertEqual(self.invoke(target, '[-2,0,3,4]').stdout, '14\n')
        with self.assertRaisesRegex(ValueError, 'already exists'):
            build_native('', target)
        self.assertEqual(self.invoke(target, '[5]').stdout, '10\n')

    def test_json(self):
        target = self.compile(reduction(''))
        for raw in ['', 'nil', '[1,]', '[-]', '[+1]', '[01]', '[-00]', '[1 2]', '[1.0]',
                    '[1e2]', '[true]', '[[1]]', '[1] []', '[2147483648]', '[-2147483649]',
                    '[9999999999999999999999999]', '[0]\x00']:
            result = self.invoke(target, raw)
            self.assertNotEqual(result.returncode, 0, raw)
            self.assertEqual(result.stdout, '')
        self.assertEqual(self.invoke(target, ' [ -0, -2147483648, 2147483647 ]\n').stdout, '-1\n')

    def test_equivalence(self):
        rng = random.Random(42)
        cases = [[], [0], [-2147483648, 2147483647]*5,
                 [rng.randint(-10000, 10000) for _ in range(4097)]]
        cases += [[rng.randrange(-2**31, 2**31) for _ in range(rng.randrange(100))]
                  for _ in range(12)]
        for index, stages in enumerate([
            '', '.filter(x=>x>0).map(x=>x*2)',
            '.map(t=>t - -2147483648).filter(a=>a!=1).map(y=>y * -7)',
            '.map(x=>x+3).filter(x=>x<=0).filter(x=>x>=-20)',
            '.filter(y=>y==0).map(x=>x-7)', '.map(x=>x * 0).filter(x=>x<1)'
        ]):
            plan = reduction(stages)
            reference = compile_fn(plan, 'auto')
            target = self.compile(plan, str(index))
            for xs in cases:
                result = self.invoke(target, json.dumps(xs))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(int(result.stdout), reference(xs))

    def test_filter_mask_preserves_zero_only(self):
        data = '[-4,0,1,3]'
        for i, (suffix, expected) in enumerate([
            ('.map(x=>x+2)', 8),
            ('.map(x=>x*2).map(x=>x-1)', 6),
            ('.map(x=>x*-2).filter(x=>x<=0)', -8),
            ('.map(x=>x*-2147483648)' * 3, 0),
        ]):
            cutoff = 100 if i == 3 else 0
            plan = reduction(f'.filter(x=>x>{cutoff})' + suffix)
            target = self.compile(plan, str(i))
            result = self.invoke(target, data)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(int(result.stdout), expected)

    def test_exact_replay(self):
        stage = '.map(x=>x * -2147483648)'
        target = self.compile(reduction(stage))
        # Each product fits but their sum may not.
        self.assertEqual(self.invoke(target, '[-2147483648]').stdout, str(2**62)+'\n')
        self.assertEqual(self.invoke(target, '[2147483647,2147483647,2]').stdout,
                         str(-2**63)+'\n')
        for raw in ['[-2147483648,-2147483648]', '[2147483647,2147483647,3]']:
            result = self.invoke(target, raw)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(int(result.stdout), sum(json.loads(raw)) * -(2**31))
        target = self.compile(reduction(stage*2), 'mul')
        self.assertEqual(self.invoke(target, '[-2]').stdout, str(-2**63)+'\n')
        self.assertEqual(int(self.invoke(target, '[2]').stdout), 2**63)
        for op in ('- 1', '+ -1'):
            target = self.compile(reduction(stage*2 + f'.map(x=>x {op})'), op)
            self.assertEqual(int(self.invoke(target, '[-2]').stdout), -2**63-1)
