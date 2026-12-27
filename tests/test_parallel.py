import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from src.frontend import parse
from src.native import build_native, emit_c, kernel

ROOT = Path(__file__).resolve().parents[1]
PLAN = parse((ROOT / 'examples/positive.ax').read_text())


class PolicyTests(unittest.TestCase):
    def test_opt_in(self):
        self.assertNotIn('omp.h', kernel(PLAN))
        self.assertIn('parallel for simd', kernel(PLAN, parallel=True))
        with self.assertRaisesRegex(ValueError, '!io'):
            emit_c(parse((ROOT / 'examples/trace.ax').read_text()), parallel=True)

    def test_python_target_rejected(self):
        result = subprocess.run([sys.executable, 'axiom.py', 'build', 'examples/positive.ax',
                                 '--parallel'], cwd=ROOT, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('requires', result.stderr)


def prepare_openmp(cls):
    if not shutil.which('cc'):
        raise unittest.SkipTest('cc required')
    cls.tmp = tempfile.TemporaryDirectory(dir=ROOT)
    cls.addClassCleanup(cls.tmp.cleanup)
    cls.folder = Path(cls.tmp.name)
    probe = subprocess.run(['cc', '-fopenmp', '-x', 'c', '-', '-o', str(cls.folder/'probe')],
                           input='#include <omp.h>\nint main(void){return omp_get_num_procs();}',
                           text=True, capture_output=True, env=dict(os.environ, TMPDIR=cls.tmp.name))
    if probe.returncode:
        raise unittest.SkipTest('OpenMP unavailable')


class ParallelExecution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_openmp(cls)

    def test_dispatch_and_sums(self):
        # Odd lengths cover SIMD tails and uneven partitions. Check every call.
        src = kernel(PLAN, parallel=True) + r"""
#include <stdlib.h>
#include <stdio.h>
int main(void) {
    size_t lengths[] = {0, 1, 1048575, 1048576, 1048577, 2097155, 8388609};
    int32_t *a = malloc(8388609 * sizeof(*a));
    if (!a) return 1;
    for (size_t i = 0; i < 8388609; i++) a[i] = i%2 ? INT32_MIN : INT32_MAX;
    for (size_t i = 0; i < sizeof lengths / sizeof *lengths; i++) {
        size_t n = lengths[i];
        int64_t out;
        if (!axiom_sum(a, n, &out) || out != ((int64_t)n+1)/2 * INT32_MAX * 2) return 2;
    }
    free(a);
    printf("%d %d %d %d %d %d %d\n", omp_get_num_procs(), axiom_workers(1048575,1),
           axiom_workers(1048576,1), axiom_workers(8388607,0), axiom_workers(8388608,0),
           axiom_workers(2097152,1), axiom_workers(2147483650ULL,1));
}
"""
        exe = self.folder / 'sums'
        build_native(src, exe, parallel=True)
        for threads in (1, 2, 4, 8):
            env = dict(os.environ, OMP_NUM_THREADS=str(threads), OMP_THREAD_LIMIT='8',
                       OMP_DYNAMIC='FALSE')
            cpus, *actual = map(int, subprocess.check_output([exe], env=env, timeout=20).split())
            cap = min(cpus, threads, 4)
            self.assertEqual(actual, [1, min(2, cap), 1, cap, cap, 1])

    def test_overflow_order(self):
        mul = '.map(x=>x * -2147483648)'
        for i, (stages, raw) in enumerate([(mul, '[-2147483648,-2147483648,1]'),
                                            (mul*2+'.map(x=>x*0)', '[2]')]):
            code = emit_c(parse('fn f(a:[i32]){a'+stages+'.sum()}'), parallel=True)
            self.assertNotIn('#pragma omp', code)
            exe = self.folder / f'overflow{i}'
            build_native(code, exe, parallel=True)
            result = subprocess.run([exe], input=raw, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(int(result.stdout), (2**63-2**31, 0)[i])

    def test_cli(self):
        exe = self.folder / 'demo'
        subprocess.run([sys.executable, 'axiom.py', 'build', 'examples/positive.ax', '--parallel',
                        '--target', 'native', '-o', str(exe)], cwd=ROOT, check=True)
        self.assertEqual(subprocess.check_output([exe], input=b'[-2,0,3,4]'), b'14\n')
