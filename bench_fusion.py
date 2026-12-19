"""Measure generated kernels only. Trace memory separately from timing."""
import random
from statistics import median
from time import perf_counter_ns
import tracemalloc


def benchmark(plan, compile_fn):
    rng = random.Random(42)
    kernels = [compile_fn(plan, mode) for mode in ('staged', 'fused')]
    print('input,n,staged_us,fused_us,staged_peak_bytes,fused_peak_bytes')
    for n in (128, 4096, 65536):
        xs = [rng.randrange(1, 2**30) for _ in range(n)]
        for label, data in [('negative', [-x for x in xs]),
                            ('mixed', [x if rng.getrandbits(1) else -x for x in xs]),
                            ('positive', xs)]:
            if kernels[0](data) != kernels[1](data):
                raise RuntimeError('reduction mismatch')
            samples = [[], []]
            loops = max(1, 65536 // n)
            for i in range(10):
                for j in (i % 2, 1 - i % 2):
                    fn = kernels[j]
                    start = perf_counter_ns()
                    for _ in range(loops):
                        fn(data)
                    samples[j].append((perf_counter_ns() - start) / loops / 1000)
            peaks = []
            for fn in kernels:
                tracemalloc.start()
                try:
                    fn(data)
                    peaks.append(tracemalloc.get_traced_memory()[1])
                finally:
                    tracemalloc.stop()
            a, b = map(median, samples)
            print(f'{label},{n},{a:.3f},{b:.3f},{peaks[0]},{peaks[1]}')
