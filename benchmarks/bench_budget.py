"""Compare pair budgets on one fixed set of eight saved powers."""
from statistics import median
from tempfile import TemporaryDirectory
from pathlib import Path
from timeit import Timer

from axiom import compile_fn, discover_plan, parse
from src.discovery import discover
from src.rulebook import remember


def single(expr):
    return parse('fn f(n:i32){range(n,n+1).map(x=>' + expr + ').sum()}')


def power(k):
    return '*'.join(['x'] * k)


def basis():
    return tuple(discover_plan(single(power(k))).pieces[0].coeffs for k in range(1, 9))


def compile_us(graph, history, expected):
    with TemporaryDirectory() as folder:
        path = Path(folder)/'rules.json'
        pieces = [discover_plan(single(power(k))).pieces[0] for k in range(1, 9)]
        remember(path, (), pieces, history)
        seed = path.read_bytes()
        if discover_plan(graph, rules=path).emit() != expected:
            raise RuntimeError('compiled plan differs')
        timer = Timer(lambda: compile_fn(graph, 'discover', rules=path),
                      setup=lambda: path.write_bytes(seed))
        return median(timer.repeat(51, 1))*1e6


def measure():
    rules = basis()
    print('case,budget,pairs,samples,plan_us,compile_us')
    for label, expr in [('miss', power(9)), ('early', power(8)+'+'+power(7)),
                        ('late', 'x+x*x')]:
        graph = single(expr)
        sample = compile_fn(graph, 'auto')
        expected = discover_plan(graph).emit()
        for history in ((), (0, 0, 0, 0)):
            def plan():
                return discover(graph, sample, rules, history=history)
            result = plan()
            if result.emit() != expected:
                raise RuntimeError(label)
            piece, = result.pieces
            us = median(Timer(plan).repeat(7, 20))*1e6/20
            total = compile_us(graph, history, expected)
            print(f'{label},{piece.limit},{piece.attempts},{len(piece.samples)},{us:.2f},{total:.2f}')


if __name__ == '__main__':
    measure()
