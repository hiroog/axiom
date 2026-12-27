"""End-to-end comparison including startup, JSON and native profile I/O."""
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile
from time import perf_counter_ns

from src.frontend import parse
from src.native import build_native, emit_c


def run(folder):
    plan = parse(Path(__file__).resolve().parents[1].joinpath('examples/positive.ax').read_text())
    for mode in ('auto', 'learn'):
        build_native(emit_c(plan, mode, parallel=True), folder / mode, parallel=True)
    print('n,records,fixed_ms,new_learning_ms,resumed_ms')
    for n in (65536, 524288, 1048576):
        row = b'[3,-1' + b',3,-1' * (n//2 - 1) + b']\n'
        expected = f'{3*n}\n'.encode()
        path = folder / f'{n}.axprof'
        trials = [[folder / 'auto', '--stream'], [folder / 'learn', '--stream'],
                  [folder / 'learn', '--stream', '--profile', path]]
        env = dict(os.environ, OMP_DYNAMIC='FALSE')
        if subprocess.check_output(trials[2], input=row*48, env=env) != expected*48:
            raise RuntimeError('training mismatch')
        snapshot = path.read_bytes()
        for count in (1, 12):
            payload = row * count
            samples = [[], [], []]
            for repeat in range(6):
                path.write_bytes(snapshot)
                for j in range(3):
                    i = (repeat + j) % 3
                    start = perf_counter_ns()
                    result = subprocess.check_output(trials[i], input=payload, env=env)
                    samples[i].append((perf_counter_ns()-start) / 1e6)
                    if result != expected * count:
                        raise RuntimeError('result mismatch')
            print(n, count, *(round(median(s), 3) for s in samples), sep=',')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir='.') as tmp:
        run(Path(tmp).resolve())
