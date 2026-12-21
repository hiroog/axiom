"""Compare the same native scalar program with and without checked i64."""
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

from axiom import parse
from native import build_native, emit_c


def benchmark(records=100000, repeats=7):
    graph = parse(Path(__file__).with_name('exact.ax').read_text())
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


if __name__ == '__main__':
    benchmark()
