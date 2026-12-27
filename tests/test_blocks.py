import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from axiom import compile_fn
from src.frontend import parse
from src.native import build_native, emit_c

ROOT = Path(__file__).resolve().parents[1]
BLOCK = 16384
LOW = -(2**31)
HIGH = 2**31-1


def reduction(stages):
    return parse('fn f(a:[i32]) { a' + stages + '.sum() }')


@unittest.skipUnless(shutil.which('cc'), 'requires cc')
class BlockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def build(self, p, name, allocation_limit=65536):
        # Fail if generated code requests a larger input array.
        guard = f'''
#include <stdlib.h>
static void *limited(void *p, size_t n) {{
    return n > {allocation_limit} ? NULL : realloc(p,n);
}}
#define realloc limited
'''
        exe = self.folder / name
        build_native(guard + emit_c(p), exe)
        return exe

    def compare(self, p, name, rows, allocation_limit=65536):
        exe = self.build(p, name, allocation_limit)
        oracle = compile_fn(p, 'staged')
        raw = ''.join(json.dumps(xs)+'\n' for xs in rows)
        out = subprocess.check_output([exe, '--stream'], input=raw, text=True, timeout=20)
        self.assertEqual(out.splitlines(), [str(oracle(xs)) for xs in rows])

    def test_boundaries_and_record_reset(self):
        p = parse((ROOT/'examples/adjusted.ax').read_text())
        rows = [[i%19-5 for i in range(n)] for n in (0,1,BLOCK-1,BLOCK,BLOCK+1,BLOCK*3+2,0)]
        self.compare(p, 'adjusted', rows)

    def test_partial_min_and_cancellation(self):
        p = reduction('.map(x=>x*-2147483648)')
        one = [0]*(BLOCK-2) + [HIGH, HIGH]
        # Each full block fits individually. Combining two crosses INT64_MIN.
        self.compare(p, 'blocks', [one*2, one*2 + [LOW]*4, [LOW]*3+[0]*BLOCK, []])
        p = reduction('.map(x=>x*1073741824)')
        minimum = [LOW]*4 + [0]*(BLOCK-4)
        self.compare(p, 'minimum', [minimum, minimum+[LOW], minimum+[LOW]+[HIGH]*9])

    def test_wide_replay_only_in_middle(self):
        p = reduction('.map(x=>x*2147483647)'*6 + '.filter(x=>x!=-1).map(x=>x+7)')
        zeros = [0]*BLOCK
        middle = [LOW]+[0]*(BLOCK-1)
        self.compare(p, 'wide', [zeros+middle+zeros, middle+middle+zeros, [0], []])

    def test_no_input_allocation(self):
        for name in ('balance', 'inverse'):
            p = parse((ROOT/'examples'/(name+'.ax')).read_text())
            self.compare(p, name, [[], [LOW,0,HIGH,0]*BLOCK, [3,3]], 0)
        for k in (-1073741824,1073741824):
            p = reduction(f'.filter(x=>x==2).map(x=>x*-2147483648).map(x=>x*{k})')
            self.compare(p, str(k), [[2]*n for n in (0,1,2,3,101,BLOCK+1)], 0)

    def test_late_error_does_not_publish(self):
        for i, p in enumerate((reduction(''), reduction('.map(x=>x*0)'),
                               reduction('.map(x=>x*2147483647)'*4))):
            exe = self.build(p, str(i))
            raw = '[]\n[' + '5,'*(BLOCK*2+1) + '2147483648]\n[3]\n'
            proc = subprocess.run([exe, '--stream'], input=raw, text=True, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, '0\n')
            self.assertIn('expected one JSON array', proc.stderr)
