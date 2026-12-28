"""Reproduce the v0.91 range comparison against v0.90 without changing checkout."""
import csv
import io
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from timeit import timeit
import tracemalloc
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
BASE = '863ef18b85d9fe69769c361fb9f4aca671554a8d'
ROUNDS = 5
EXAMPLES = ('even_sum', 'above_100', 'multiples_of_six', 'exclude_threes',
            'stepped_sum', 'countdown', 'count_threes', 'max_seven',
            'nth_seven', 'slice_sevens', 'adaptive_sum')
EXTRA = {
    'window_count': 'range(n,0,-2).filter(x=>x%3!=0).filter(x=>x%5!=1).skip(100).take(50).count()',
    'window_sum': 'range(n,0,-2).filter(x=>x%3!=0).filter(x=>x%5!=1).skip(100).take(50).sum()',
    'short_count': 'range(0,n).filter(x=>x%3!=0).skip(2).take(25).count()',
    'nearest': 'range(-100,n).filter(x=>x%3!=0).map(x=>x*x).min()',
}


def measure(folder, baseline):
    sys.path.insert(0, folder)
    from axiom import compile_fn, parse
    cases = {name: (ROOT/'examples'/f'{name}.ax').read_text(encoding='utf8')
             for name in EXAMPLES}
    cases.update({name: f'fn f(n:i32){{{body}}}' for name, body in EXTRA.items()})
    rows = []
    for name, source in cases.items():
        graph = parse(source)
        def build():
            return compile_fn(graph, 'auto')
        fast = build()
        compile_us = timeit(build, number=10)*1e5
        tracemalloc.start()
        build()
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        ref = compile_fn(graph, 'staged')
        inputs = (707 if name == 'nth_seven' else 10, 1000, 1000000)
        if name in ('adaptive_sum', 'short_count'):
            inputs = (2, 3, 10, 16, 32, 33, 1000, 1000000)
        elif name == 'stepped_sum':
            inputs = (10, 21, 22, 1000, 1000000)
        elif name.startswith('window_'):
            inputs = (10, 200, 201, 1000, 1000000)
        for n in inputs:
            answer = fast(n)
            if not baseline and answer != ref(n):
                raise ValueError((name, n, answer, ref(n)))
            def timed(fn, calls):
                return timeit('fn(n)', globals={'fn': fn, 'n': n}, number=calls)*1e6/calls
            auto = timed(fast, 2000 if name in EXTRA else 10000)
            staged = None if baseline else timed(ref, max(1, 10000//n))
            rows.append((name, n, answer, compile_us, peak, auto, staged))
    print(json.dumps(rows))


def compare(path):
    samples = [[], []]
    with TemporaryDirectory() as tmp:
        data = subprocess.check_output(['git', 'archive', '--format=zip', BASE,
                                        'src', 'axiom.py', 'c_templates'], cwd=ROOT)
        with ZipFile(io.BytesIO(data)) as archive:
            archive.extractall(tmp)
        for trial in range(ROUNDS):
            for version in ((0, 1) if trial%2 == 0 else (1, 0)):
                folder = (tmp, ROOT)[version]
                raw = subprocess.check_output([sys.executable, '-I', __file__,
                                               '--worker', folder, str(version)])
                samples[version].append(json.loads(raw))
    with path.open('w', encoding='utf8', newline='') as output:
        writer = csv.writer(output, lineterminator='\n')
        writer.writerow(['case', 'n', 'answer', 'compile090_us', 'compile091_us',
                         'peak090_bytes', 'peak091_bytes', 'auto090_us', 'auto091_us',
                         'staged091_us', 'vs090', 'vs_staged'])
        for i, row in enumerate(samples[0][0]):
            if any(run[i][:3] != row[:3] for runs in samples for run in runs):
                raise ValueError(f'version mismatch for {row[:2]}')
            metrics = [median(run[i][j] for run in runs) for j in (3,4,5) for runs in samples]
            old, new = metrics[-2:]
            staged = median(run[i][6] for run in samples[1])
            writer.writerow(row[:3] + [round(x, 5) for x in metrics+[staged, old/new, staged/new]])


if __name__ == '__main__':
    if sys.argv[1:2] == ['--worker']:
        measure(sys.argv[2], sys.argv[3]=='0')
    else:
        compare(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'benchmarks/results/range_v091.csv')
