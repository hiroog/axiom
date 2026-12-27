"""Measure complete dispatch cost, including all learning probes, without JSON."""
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile

from src.frontend import parse
from src.native import build_native, kernel


HARNESS = r'''
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    if (argc != 2) return 1;
    size_t n = strtoul(argv[1], NULL, 10);
    if (n < 4096 || n > 16777216) return 1;
    int32_t *data = malloc(n * sizeof(*data));
    if (!data) return 2;
    int64_t expected = 0;
    uint32_t state = 42;
    for (size_t i = 0; i < n; ++i) {
        state = state * 1664525u + 1013904223u;
        data[i] = (int32_t)(state >> 1) - 1073741824;
        if (data[i] > 0) expected += data[i] * 2LL;
    }
    double total = 0, tail = 0;
    int counts[5] = {0};
    for (int i = 0; i < 128; ++i) {
        int64_t out;
        double start = omp_get_wtime();
        if (!axiom_sum(data, n, &out)) return 3;
        double elapsed = omp_get_wtime() - start;
        if (out != expected) return 4;
        total += elapsed;
        if (i >= 96) tail += elapsed;
#ifdef AXIOM_LEARN
        if (axiom_last < 0 || axiom_last > 4) return 5;
        ++counts[axiom_last];
#endif
    }
    printf("%.3f %.3f", total*1e6, tail*1e6/32);
    for (int i = 0; i < 5; ++i) printf(" %d", counts[i]);
    puts("");
    free(data);
}
'''


def run(folder):
    plan = parse(Path(__file__).resolve().parents[1].joinpath('examples/positive.ax').read_text())
    paths = [folder / mode for mode in ('auto', 'learn')]
    for path in paths:
        build_native(kernel(plan, path.name, parallel=True) + HARNESS, path, parallel=True)
    print('n,fixed_total_us,learn_total_us,fixed_last32_avg_us,learn_last32_avg_us,'
          'plain,simd,parallel2,parallel3,parallel4')
    for n in (65536, 524288, 1048576, 2500003, 8388608):
        samples = [[], []]
        counts = [0] * 5
        for trial in range(6):
            for i in (trial % 2, 1 - trial % 2):
                result = subprocess.check_output([paths[i], str(n)], text=True,
                                                 env=dict(os.environ, OMP_DYNAMIC='FALSE'))
                total, tail, *arms = result.split()
                samples[i].append((float(total), float(tail)))
                counts = [x + int(y) for x, y in zip(counts, arms)]
        times = [round(median(row[j] for row in rows), 3)
                 for j in (0, 1) for rows in samples]
        print(n, *times, *counts, sep=',')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir='.') as tmp:
        run(Path(tmp).resolve())
