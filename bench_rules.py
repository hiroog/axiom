"""Measure compilation from parsed IR, including rule file I/O."""
from itertools import count
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from timeit import Timer

from axiom import compile_fn, discover_plan, parse


def load(name):
    return parse(Path(__file__).with_name(name).read_text())


def measure():
    print('program,auto_us,discover_us,first_save_us,reuse_us')
    for name in ('pattern_alt.ax', 'squares.ax', 'cancellation.ax', 'misleading.ax'):
        graph = load(name)
        with TemporaryDirectory() as folder:
            rules = Path(folder) / 'saved.json'
            seed = load('pattern.ax') if name == 'pattern_alt.ax' else graph
            discover_plan(seed, rules=rules)
            hit = discover_plan(graph, rules=rules)
            if not hit.pieces or any(piece.samples for piece in hit.pieces):
                raise RuntimeError('expected full reuse')
            ids = count()
            builds = (
                lambda: compile_fn(graph, 'auto'),
                lambda: compile_fn(graph, 'discover'),
                lambda: compile_fn(graph, 'discover', rules=Path(folder)/str(next(ids))),
                lambda: compile_fn(graph, 'discover', rules=rules),
            )
            times = [median(Timer(fn).repeat(7, 20))*1e6/20 for fn in builds]
            print(name, *(f'{us:.2f}' for us in times), sep=',')


if __name__ == '__main__':
    measure()
