"""Compare generated Python and native positive.ax on Linux, excluding builds."""
import ctypes as ct
import json
import os
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

from axiom import compile_fn, emit, parse
from src.native import build_native, emit_c, kernel


def measure(a, b, expected, loops):
    samples = [[], []]
    for trial in range(10):
        for i in (trial % 2, 1 - trial % 2):
            fn = (a, b)[i]
            start = perf_counter_ns()
            for _ in range(loops):
                value = fn()
            elapsed = perf_counter_ns() - start
            if value != expected:
                raise RuntimeError('result mismatch')
            samples[i].append(elapsed / loops / 1000)
    return [round(median(xs), 3) for xs in samples]


def bench(folder):
    plan = parse(Path(__file__).resolve().parents[1].joinpath('examples/positive.ax').read_text())
    python_fn = compile_fn(plan, 'auto')
    script = folder / 'positive.py'
    script.write_text(emit(plan, 'auto', 1024))
    binary = folder / 'positive'
    build_native(emit_c(plan), binary)
    lib = folder / 'kernel.so'
    subprocess.run(['cc', '-std=c11', '-O3', '-fPIC', '-shared', '-x', 'c', '-', '-o', str(lib)],
                   text=True, input=kernel(plan), check=True, env=dict(os.environ, TMPDIR=str(folder)))
    fn = ct.CDLL(str(lib)).axiom_sum
    fn.argtypes = [ct.POINTER(ct.c_int32), ct.c_size_t, ct.POINTER(ct.c_int64)]
    fn.restype = ct.c_int
    out = ct.c_int64()

    def call_c():
        if not fn(buffer, n, ct.byref(out)):
            raise OverflowError
        return out.value

    def run(cmd):
        return int(subprocess.check_output(cmd, input=payload))

    print('n,scope,python_us,native_us')
    rng = random.Random(42)
    for n in (4096, 65536):
        xs = [rng.randrange(-2**31, 2**31) for _ in range(n)]
        buffer = (ct.c_int32 * n)(*xs)
        payload = json.dumps(xs).encode()
        expected = sum(x*2 for x in xs if x > 0)
        times = measure(lambda: python_fn(xs), call_c, expected, 524288 // n)
        print(n, 'kernel', *times, sep=',')
        times = measure(lambda: run([sys.executable, script]), lambda: run([binary]), expected, 1)
        print(n, 'process', *times, sep=',')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir='.') as tmp:
        bench(Path(tmp).resolve())
