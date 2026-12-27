import os
from pathlib import Path
import subprocess
import sys
import unittest

from src.frontend import parse
from src.native import build_native, kernel
from tests import test_parallel

ROOT = Path(__file__).resolve().parents[1]


class LearningChecks(unittest.TestCase):
    def test_constraints(self):
        with self.assertRaisesRegex(ValueError, 'parallel'):
            kernel(test_parallel.PLAN, 'learn')
        with self.assertRaisesRegex(ValueError, '!io'):
            kernel(parse((ROOT / 'examples/trace.ax').read_text()), 'learn', parallel=True)
        for expr in ['.map(x=>x*2147483647)', '.map(x=>x*2147483647)'*2+'.map(x=>x*0)']:
            plan = parse('fn f(a:[i32]){a'+expr+'.sum()}')
            with self.assertRaisesRegex(ValueError, 'safe'):
                kernel(plan, 'learn', parallel=True)


class LearningExecution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_parallel.prepare_openmp(cls)
        cls.exe = cls.folder / 'learn'
        subprocess.run([sys.executable, 'axiom.py', 'build', 'examples/positive.ax', '--parallel',
                        '--mode', 'learn', '--target', 'native', '-o', str(cls.exe)],
                       cwd=ROOT, check=True)

    def test_stream_buckets(self):
        row = '[' + ','.join(['3,-1']*2048) + ']'
        rows = [row, row, '[]', row, row, row, row, row[:-1]+','+row[1:]]
        r = subprocess.run([self.exe, '--stream', '--stats'], check=True,
                           input='\r\n'.join(rows), text=True, capture_output=True)
        self.assertEqual(r.stdout.splitlines(), ['12288']*2+['0']+['12288']*4+['24576'])
        modes = [line.split()[1] for line in r.stderr.splitlines()]
        self.assertEqual(modes[:5], ['mode=simd']*3+['mode=plain']*2)
        self.assertEqual(modes[-1], 'mode=simd')

    def test_bad_record_stops(self):
        for bad in ['[2,\n3]', '[2][3]', '[true]', '', '[-2147483649]']:
            r = subprocess.run([self.exe, '--stream'], text=True, capture_output=True,
                               input='[4]\n'+bad+'\n[8]\n')
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(r.stdout, '8\n')
        self.assertEqual(subprocess.check_output([self.exe], input=b'[1,\n2]'), b'6\n')

    def test_safe_limit(self):
        plan = parse('fn f(a:[i32]){a.map(x=>x*524288).sum()}')
        code = kernel(plan, 'learn', parallel=True) + """
int main(void) {
    static int32_t xs[8193];
    int64_t result;
    for (int i=0; i<8193; ++i) xs[i] = INT32_MIN;
    if (!axiom_sum(xs, 8191, &result) || axiom_last != 1) return 1;
    if (!axiom_sum(xs, 8192, &result) || result != INT64_MIN || axiom_last != -1) return 2;
    if (axiom_sum(xs, 8193, &result) || axiom_last != -1) return 3;
}
"""
        path = self.folder / 'safe'
        build_native(code, path, parallel=True)
        subprocess.run([path], check=True)

    def test_policy_with_synthetic_costs(self):
        code = kernel(test_parallel.PLAN, 'learn', parallel=True) + """
int main(void) {
    AxiomHistory h = {0};
    for (int i = 0; i < 10; ++i) {
        int arm = choose_arm(&h, 4);
        observe(&h, 4, arm, arm == 3 ? 1.0 : 5.0);
    }
    if (choose_arm(&h, 4) != 3) return 1;
    observe(&h, 4, 3, 30.0);
    if (choose_arm(&h, 4) == 3) return 2;
    AxiomHistory pair = {.calls=63, .cost={10, 1}};
    if (choose_arm(&pair, 1) != 1) return 3;
    pair.calls = 255;
    if (choose_arm(&pair, 1) != 1) return 4;
    pair.cost[0] = 1.05;
    if (choose_arm(&pair, 1) != 0) return 5;
    pair.stable = 16;
    pair.baseline = 1;
    if (choose_arm(&pair, 1) != 1) return 6;
    observe(&pair, 1, 1, 2);
    observe(&pair, 1, 1, 2);
    if (!pair.calls || pair.slow != 2) return 7;
    observe(&pair, 1, 1, 1);
    if (pair.slow != 0) return 8;
    for (int i = 0; i < 3; ++i) observe(&pair, 1, 1, 2);
    if (pair.calls || pair.stable || pair.cost[1]) return 9;
    for (int i = 0; i < 4; ++i) {
        int next = choose_arm(&pair, 1);
        observe(&pair, 1, next, next ? 2 : 1);
    }
    if (choose_arm(&pair, 1) != 0) return 10;
}
"""
        path = self.folder / 'policy'
        build_native(code, path, parallel=True)
        subprocess.run([path], check=True)

    def test_real_teams(self):
        code = kernel(test_parallel.PLAN, 'learn', parallel=True) + """
int main(void) {
    static int32_t xs[2100001];
    int64_t result;
    for (int i=0; i<2100001; ++i) xs[i] = i%2 ? -2 : 3;
    int cap = axiom_workers(2100001, 1);
    unsigned seen = 0;
    for (int i=0; i<14; ++i) {
        if (!axiom_sum(xs, 2100001, &result) || result != 6300006) return 1;
        if (axiom_last < 0 || axiom_last > cap) return 2;
        seen |= 1u << axiom_last;
    }
    return seen != (1u << (cap + 1)) - 1;
}
"""
        path = self.folder / 'teams'
        build_native(code, path, parallel=True)
        for threads in ('1', '2', '4'):
            subprocess.run([path], env=dict(os.environ, OMP_NUM_THREADS=threads), check=True)
