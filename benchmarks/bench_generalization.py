"""Compare compilation of weighted.ax from the same parsed graph."""
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from timeit import Timer

from axiom import compile_fn, discover_plan, parse


def load(name):
    return parse(Path(__file__).resolve().parents[1].joinpath(name).read_text())


def measure():
    graph = load('examples/weighted.ax')
    with TemporaryDirectory() as folder:
        saved = Path(folder) / 'rules.json'
        for name in ('examples/triangular.ax', 'examples/squares.ax'):
            discover_plan(load(name), rules=saved)
        seed = saved.read_bytes()
        cold = discover_plan(graph)
        first = discover_plan(graph, rules=saved)
        warm = discover_plan(graph, rules=saved)
        if not first.pieces[-1].proposal or not cold.emit() == first.emit() == warm.emit():
            raise RuntimeError('expected verified generalization and identical output')

        print('plan,samples,compile_us')
        for label, plan in [('auto', None), ('discover', cold),
                            ('generalized', first), ('reused', warm)]:
            mode = 'auto' if plan is None else 'discover'
            path = saved if label in ('generalized', 'reused') else None
            # Restore the two examples before timing each first encounter.
            def setup():
                if label == 'generalized':
                    saved.write_bytes(seed)

            timer = Timer(lambda: compile_fn(graph, mode, rules=path), setup=setup)
            us = median(timer.repeat(101, 1)) * 1e6
            count = sum(len(p.samples) for p in plan.pieces) if plan else '-'
            print(f'{label},{count},{us:.2f}')


if __name__ == '__main__':
    measure()
