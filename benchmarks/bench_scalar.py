"""Compare the same native scalar program with and without checked i64."""
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

from axiom import parse
from src.native import build_native, emit_c


def benchmark(records=100000, repeats=7):
    graph = parse(Path(__file__).resolve().parents[1].joinpath('examples/exact.ax').read_text())
    auto = emit_c(graph)
    assert '#define TRY_I64 1' in auto
    with TemporaryDirectory() as d:
        programs = {}
        for name, code in [('exact', auto.replace('#define TRY_I64 1', '#define TRY_I64 0')),
                           ('auto', auto), ('learn', emit_c(graph, 'learn'))]:
            programs[name] = Path(d)/name
            build_native(code, programs[name])
        print('input,mode,records,median_ms,stats')
        for case, pattern in [('small', [12345]), ('overflow', [2**62]), ('wide', [10**60]),
                              ('mixed', [12345, 2**62, 10**60, 42])]:
            values = (pattern * (records // len(pattern) + 1))[:records]
            data = ''.join(f'{n}\n' for n in values).encode()
            expected = ''.join(f'{2*n+1}\n' for n in values).encode()
            source, output = Path(d)/'input', Path(d)/'output'
            source.write_bytes(data)
            times = {name: [] for name in programs}
            stats = {}
            for i in range(repeats+1):
                names = list(programs)
                for name in names[i%3:] + names[:i%3]:
                    with source.open('rb') as src, output.open('wb') as dst:
                        start = perf_counter()
                        result = subprocess.run([programs[name], '--stream', '--stats'],
                                                stdin=src, stdout=dst, stderr=subprocess.PIPE, check=True)
                        elapsed = perf_counter() - start
                    if output.read_bytes() != expected:
                        raise ValueError(f'incorrect output for {case} {name}')
                    if i:
                        times[name].append(elapsed * 1000)
                    stats[name] = ' '.join(result.stderr.decode().splitlines())
            for name in programs:
                print(f'{case},{name},{records},{median(times[name]):.2f},{stats[name]}')


def benchmark_zero_test(records=10000, repeats=7):
    """Time the generated Python function, excluding compilation and I/O."""
    from axiom import compile_fn
    graph = parse('fn main(x:int,y:int,z:int){let a=2*x*x+2*y*y+2*z*z-2*x*y-2*y*z-2*z*x; '
                  'if a==0 {1} else {0}}')
    fn = compile_fn(graph, 'auto')
    print('bits,records,median_ms')
    for bits in (30, 256, 1024):
        x = 2**bits - 7
        inputs = [(x, x+0, x+0), (x, x+0, x+1), (x, x-1, x+0), (-x, x, x+0)]
        assert [fn(args) for args in inputs] == [1, 0, 0, 0]
        batch = inputs * (records // 4)
        times = []
        for _ in range(repeats):
            start = perf_counter()
            total = sum(fn(args) for args in batch)
            times.append((perf_counter() - start) * 1000)
            if total != len(batch) // 4:
                raise ValueError('incorrect zero test')
        print(bits, len(batch), round(median(times), 3), sep=',')


def benchmark_equal_branch(records=10000, repeats=7):
    """Measure Python auto with all equal inputs and with one mismatch."""
    from axiom import compile_fn
    g = parse('fn main(x:int,y:int,z:int){let d=(x-y)*(x-y)+(y-z)*(y-z); '
              'let total=x*x+y*y+z*z; if d==0 {total} else {0}}')
    fn = compile_fn(g, 'auto')
    print('bits,equal,records,median_ms')
    for bits in (30, 256, 1024):
        x = 2**bits - 7
        for equal in (True, False):
            args = (x, x+0, x+int(not equal))
            expected = 3*x*x if equal else 0
            times = []
            for _ in range(repeats):
                start = perf_counter()
                for _ in range(records):
                    result = fn(args)
                times.append((perf_counter() - start) * 1000)
                if result != expected:
                    raise ValueError('incorrect branch result')
            print(bits, equal, records, round(median(times), 3), sep=',')


def benchmark_polynomial_branch(records=10000, repeats=7):
    """Measure Python auto with all equal inputs and with one mismatch."""
    from axiom import compile_fn
    g = parse('fn main(x:int,y:int,z:int){let d=(x-y)*(x-y)+(y-z)*(y-z); '
              'let total=x*x*x+y*y*y+z*z*z+x+y+z+5; if d==0 {total} else {0}}')
    fn = compile_fn(g, 'auto')
    print('bits,equal,records,median_ms')
    for bits in (30, 256, 1024):
        x = 2**bits - 7
        for equal in (True, False):
            args = (x, x+0, x+int(not equal))
            expected = 3*x**3+3*x+5 if equal else 0
            times = []
            for _ in range(repeats):
                start = perf_counter()
                for _ in range(records):
                    result = fn(args)
                times.append((perf_counter() - start) * 1000)
                if result != expected:
                    raise ValueError('incorrect branch result')
            print(bits, equal, records, round(median(times), 3), sep=',')


def benchmark_caller_equality(records=10000, repeats=7):
    """Measure Python auto with all equal inputs and with one mismatch."""
    from axiom import compile_fn
    g = parse('fn score(a:int,b:int){if a==b {a+b} else {a*b}} '
              'fn main(x:int,y:int){let t=score(x,y); if x==y {t} else {0}}')
    fn = compile_fn(g, 'auto')
    print('bits,equal,records,median_ms')
    for bits in (30, 256, 1024):
        x = 2**bits - 7
        for equal in (True, False):
            args = (x, x+int(not equal))
            expected = 2*x if equal else 0
            times = []
            for _ in range(repeats):
                start = perf_counter()
                for _ in range(records):
                    result = fn(args)
                times.append((perf_counter() - start) * 1000)
                if result != expected:
                    raise ValueError('incorrect branch result')
            print(bits, equal, records, round(median(times), 3), sep=',')


if __name__ == '__main__':
    benchmark()
