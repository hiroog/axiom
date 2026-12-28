"""Compare the checked-out compiler with the pinned v0.75 tree, offline."""
import csv
import io
from itertools import product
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
BASE = '4fdc65962052bbe25db6f493a78df4a818e8ffe2'
ROUNDS = 7
CALLS = 10000
SCORE = 'fn score(x:int,y:int){if y>0 {x+1} else if x<0 {x*x} else {x-1}} '
# Name, source, input that uses the result, input that bypasses it.
CASES = [
    ('order', 'fn score(x:int,y:int){if x>y {x-y} else {x*y}} '
     'fn main(x:int,y:int){let t=score(x,y); if x>y {t} else {0}}',
     lambda n: ((n,n-1), (n,n+1))),
    ('transitive', 'fn score(x:int,z:int){if x>z {x-z} else {x*z}} '
     'fn main(a:int,b:int,c:int){let t=score(a,c); if a>b {if b>c {t} else {0}} else {0}}',
     lambda n: ((n,n-1,n-2), (n,n-1,n+1))),
    ('range', 'fn score(x:int){if x>0 {x+1} else {x*x}} '
     'fn main(x:int){let t=score(x); if x>10 {t} else {0}}',
     lambda n: (n, -n)),
    ('partial', SCORE+'fn main(x:int,y:int){let t=score(x,y); if x>=0 {t} else {0}}',
     lambda n: ((n,0), (-n,0))),
    ('shared', SCORE+'fn main(x:int,y:int){let t=score(x,y); let u=if x>=0 {t} else {0}; u+t}',
     lambda n: ((n,0), (-n,0))),
    ('control', 'fn main(x:int,y:int){if x>y {x-y} else {x*y}}',
     lambda n: ((n,n-1), (n,n+1))),
]


def measure(root):
    sys.path.insert(0, root)
    from axiom import compile_fn, parse
    rows = []
    for name, source, inputs in CASES:
        graph = parse(source)
        fn = compile_fn(graph, 'auto')
        ref = compile_fn(graph, 'staged')
        domain = (-2**160, -1, 0, 1, 10, 11, 2**160)
        for args in product(domain, repeat=graph.arity):
            arg = args[0] if graph.arity == 1 else args
            if fn(arg) != ref(arg):
                raise ValueError((name, arg))
        build = lambda: compile_fn(graph, 'auto')
        compile_ms = timeit(build, number=20) * 50
        tracemalloc.start()
        build()
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        for bits in (30, 1024):
            for path, arg in zip(('true', 'false'), inputs(2**bits-7)):
                if fn(arg) != ref(arg):
                    raise ValueError((name, arg))
                ms = timeit('fn(arg)', globals={'fn':fn, 'arg':arg}, number=CALLS)*1000
                rows.append((name, bits, path, compile_ms, peak, ms))
    print(json.dumps(rows))


def compare(output):
    samples = {'075': [], '080': []}
    with TemporaryDirectory() as tmp:
        archive = subprocess.check_output(['git', 'archive', '--format=zip', BASE], cwd=ROOT)
        with ZipFile(io.BytesIO(archive)) as files:
            files.extractall(tmp)
        versions = [('075', tmp), ('080', ROOT)]
        for i in range(ROUNDS):
            for version, folder in (versions if i % 2 == 0 else reversed(versions)):
                data = subprocess.check_output([sys.executable, '-I', __file__, '--worker', folder])
                samples[version].append(json.loads(data))
    with output.open('w', encoding='utf8', newline='') as f:
        writer = csv.writer(f, lineterminator='\n')
        writer.writerow(['case','bits','path','compile075_ms','compile080_ms',
                         'peak075_bytes','peak080_bytes','run075_ms','run080_ms','speedup'])
        for i, row in enumerate(samples['075'][0]):
            stats = [median(run[i][j] for run in runs)
                     for j in (3,4,5) for runs in samples.values()]
            writer.writerow(row[:3]+[round(v, 4) for v in stats+[stats[-2]/stats[-1]]])


if __name__ == '__main__':
    if sys.argv[1:2] == ['--worker']:
        measure(sys.argv[2])
    else:
        compare(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'benchmarks/results/caller_v080.csv')
