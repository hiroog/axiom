"""Reproduce the v0.99 range comparison against v0.98 without changing checkout."""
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
BASE = '1fa32e57b01bb03fdbec7e7f4b7192788f409f46'
ROUNDS = 5
EXAMPLES = ('even_sum', 'above_100', 'multiples_of_six', 'exclude_threes',
            'stepped_sum', 'countdown', 'count_threes', 'max_seven',
            'nth_seven', 'slice_sevens', 'adaptive_sum', 'adaptive_map', 'fused_scan',
            'shared_stats', 'fused_stats', 'branched_stats')
EXTRA = {
    'window_count': 'range(n,0,-2).filter(x=>x%3!=0).filter(x=>x%5!=1).skip(100).take(50).count()',
    'window_sum': 'range(n,0,-2).filter(x=>x%3!=0).filter(x=>x%5!=1).skip(100).take(50).sum()',
    'short_count': 'range(0,n).filter(x=>x%3!=0).skip(2).take(25).count()',
    'scan_one': 'range(0,n).filter(x=>x%3!=0).skip(2).take(250).sum()',
    'scan_two': 'range(0,n).filter(x=>x%3!=0).filter(x=>x%5!=0).skip(2).take(250).sum()',
    'scan_repeat': 'range(0,n).filter(x=>x%3!=0).filter(x=>x%3!=0).skip(2).take(250).sum()',
    'map_affine': 'range(0,n).filter(x=>x%3!=0).skip(2).take(250).map(x=>2*x+1).sum()',
    'map_square': 'range(0,n).filter(x=>x%3!=0).skip(2).take(250).map(x=>x*x).sum()',
    'map_early': 'range(0,n).filter(x=>x%3!=0).map(x=>x*x-4).skip(2).map(x=>x*x+1).take(8).sum()',
    'map_cancel': 'range(0,n).filter(x=>x%3!=0).map(x=>x-9).skip(2).map(x=>x+9).take(8).sum()',
    'map_identity': 'range(0,n).filter(x=>x%3!=0).skip(2).take(250).map(x=>x*x-x*x+x).sum()',
    'shared_reverse': ('let xs=range(n,0,-2).filter(x=>x%3!=0).skip(1).take(40); '
                       'let a=xs.max(); let b=xs.min(); let c=xs.nth(0); let d=xs.count(); a+b+c+d'),
    'shared_maps': ('let xs=range(-20,n).filter(x=>x%5!=0); let a=xs.min(); let b=xs.max(); '
                    'let c=xs.map(x=>x*x).max(); let d=xs.count(); a+b+c+d'),
    'branch_windows': ('let xs=range(0,n).filter(x=>x%3!=0); let ys=xs.skip(1).take(4); '
                       'let zs=xs.skip(3).take(6); let a=ys.sum(); let b=zs.max(); '
                       'let c=ys.count(); let d=zs.nth(0); a+b+c+d'),
    'branch_open': ('let xs=range(0,n).filter(x=>x%3!=0); let ys=xs.filter(x=>x%5!=1); '
                    'let a=ys.max(); let b=xs.min(); let c=ys.sum(); a+b+c'),
    'constant_min': 'range(0,n).filter(x=>x%3!=0).map(x=>7).min()',
    'constant_nth': 'range(n,0,-2).filter(x=>x%3!=0).skip(1).take(4).map(x=>x-x+7).nth(2)',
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
        elif name in ('adaptive_map', 'fused_scan') or name.startswith('map_'):
            inputs = (10, 24, 29, 30, 32, 33, 36, 37, 41, 42, 48, 49, 1000, 1000000)
        elif name == 'branch_open':
            inputs = (10, 24, 25, 26, 38, 39, 40, 1000, 1000000)
        elif name == 'shared_stats':
            inputs = (10, 24, 37, 38, 1000, 1000000)
        elif name.startswith('scan_'):
            inputs = (33, 37, 38, 48, 49, 64, 65, 1000, 1000000)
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
            auto = timed(fast, 2000 if name in EXTRA or name in ('shared_stats', 'fused_stats', 'branched_stats') else 10000)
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
        writer.writerow(['case', 'n', 'answer', 'compile098_us', 'compile099_us',
                         'peak098_bytes', 'peak099_bytes', 'auto098_us', 'auto099_us',
                         'staged099_us', 'vs098', 'vs_staged'])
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
        compare(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'benchmarks/results/range_v099.csv')
