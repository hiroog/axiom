"""Compare v0.11 closed forms and v0.12 discovery on the same machine."""
from pathlib import Path
from statistics import median
from timeit import Timer

from axiom import compile_fn, parse


def measure():
    print('program,mode,compile_us,call_ns')
    for name in ('examples/pattern.ax', 'examples/squares.ax', 'examples/cancellation.ax', 'examples/misleading.ax'):
        graph = parse(Path(__file__).resolve().parents[1].joinpath(name).read_text())
        funcs = [compile_fn(graph, mode) for mode in ('auto', 'discover')]
        for n in (-2**31, -1, 0, 1, 5, 6, 100, 10**6, 2**31-1):
            if funcs[0](n) != funcs[1](n):
                raise RuntimeError((name, n))
        for mode, fn in zip(('auto', 'discover'), funcs):
            build = Timer(lambda: compile_fn(graph, mode))
            call = Timer(lambda: fn(1000000))
            us = median(build.repeat(7, 10)) * 1e6 / 10
            ns = median(call.repeat(7, 100000)) * 1e9 / 100000
            print(f'{name},{mode},{us:.2f},{ns:.2f}')


if __name__ == '__main__':
    measure()
