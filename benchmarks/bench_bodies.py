"""Compare body construction and Python auto compilation on identical sources."""
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from axiom import emit
from src.frontend import build_ir, parse_ir, read_declarations


def workloads(folder):
    yield 'examples', [p.read_text(encoding='utf-8') for p in sorted(folder.glob('*/*.ax'))]
    yield 'expression', ['fn f(n:int){' + '+'.join(['n*2']*300) + '}']
    prefix = 'fn m(x:int){x*2+1} fn main(n:int){'
    yield 'repeated', [prefix + '+'.join(['m(n)']*300) + '}']
    yield 'distinct', [prefix + '+'.join(f'm(n+{i})' for i in range(300)) + '}']


def measure(sources, repeats=15):
    parsed = [(s, *read_declarations(s)) for s in sources]
    expected = [emit(parse_ir(s).optimize(), 'auto', 1024) for s in sources]
    bodies, full = [], []
    for _ in range(repeats):
        start = perf_counter_ns()
        graphs = [build_ir(*args) for args in parsed]
        middle = perf_counter_ns()
        actual = [emit(parse_ir(s).optimize(), 'auto', 1024) for s in sources]
        end = perf_counter_ns()
        if actual != expected or [emit(g.optimize(), 'auto', 1024) for g in graphs] != expected:
            raise ValueError('compiler output changed during benchmark')
        bodies.append((middle-start)/1e6)
        full.append((end-middle)/1e6)
    return median(bodies), median(full)


if __name__ == '__main__':
    print('workload,files,body_ms,full_ms')
    for name, sources in workloads(Path(__file__).resolve().parents[1]):
        body, full = measure(sources)
        print(f'{name},{len(sources)},{body:.3f},{full:.3f}')
