"""Compare cold-start policies on the same changing input stream."""
import csv
from math import ceil
import random
import sys
from time import perf_counter_ns

from axiom import compile_fn


def workload(seed):
    rng = random.Random(seed)
    for phase, n in [('small', 128), ('random', 8192), ('ascending', 8192),
                     ('prefix_only', 8192), ('ascending_again', 8192),
                     ('descending', 8192)]:
        for _ in range(128):
            xs = [rng.randrange(-2**31, 2**31) for _ in range(n)]
            if phase.startswith('ascending'):
                xs.sort()
            if phase == 'descending':
                xs.sort(reverse=True)
            if phase == 'prefix_only':
                xs[:16] = sorted(xs[:16])
            yield phase, xs


def run():
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(['seed', 'phase', 'mode', 'calls', 'total_ms', 'p99_us',
                     'learn_sort_calls', 'learn_heap_calls'])
    for seed in (71, 72, 73):
        modes = ['auto', 'learn', 'periodic', 'sort', 'heap']
        funcs = {mode: compile_fn(10, mode if mode != 'periodic' else 'learn')
                 for mode in modes}
        # Reproduce v0.2's schedule with the same runtime and inputs.
        funcs['periodic'].probe_due = lambda count, _: count == 1 or (count + 1) % 32 == 0
        samples = {}
        for i, (phase, xs) in enumerate(workload(seed)):
            expected = sorted(xs)[:10]
            offset = (seed + i) % len(modes)
            for mode in modes[offset:] + modes[:offset]:
                fn = funcs[mode]
                start = perf_counter_ns()
                result = fn(xs)
                duration = perf_counter_ns() - start
                if result != expected:
                    raise RuntimeError((seed, phase, mode, i))
                for group in (phase, 'all'):
                    times, arms = samples.setdefault((group, mode), ([], []))
                    times.append(duration)
                    if mode in ('learn', 'periodic'):
                        arms.append(fn.last)
        for (phase, mode), (times, arms) in samples.items():
            p99 = sorted(times)[ceil(len(times)*0.99) - 1]
            writer.writerow([seed, phase, mode, len(times),
                             f'{sum(times)/1e6:.3f}', f'{p99/1e3:.3f}',
                             arms.count('sort') if arms else '',
                             arms.count('heap') if arms else ''])


if __name__ == '__main__':
    run()
