"""Compare serial and automatic OpenMP kernels in fresh and warm processes."""
import os
from pathlib import Path
from statistics import median
import subprocess
import tempfile

from src.frontend import parse
from src.native import build_native, kernel

HARNESS = r'''
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
    if (argc != 2) return 1;
    size_t n = strtoul(argv[1], NULL, 10);
    if (n == 0 || n > 16777216) return 1;
    int32_t *a = malloc(n * sizeof(*a));
    if (!a) return 2;
    int64_t expected = 0;
    uint32_t state = 42;
    for (size_t i = 0; i < n; i++) {
        state = state * 1664525u + 1013904223u;
        a[i] = (int32_t)(state >> 1) - 1073741824;
        if (a[i] > 0) expected += a[i] * 2LL;
    }
    double cold = 0, warm = 0;
    for (int i = 0; i <= 16; ++i) {
        int64_t result;
        double start = now();
        if (!axiom_sum(a, n, &result)) return 3;
        double elapsed = now() - start;
        if (result != expected) return 4;
        if (i == 0) cold = elapsed;
        else warm += elapsed;
    }
    printf("%.3f %.3f\n", cold * 1e6, warm * 1e6 / 16);
    free(a);
}
'''


def run(folder):
    plan = parse(Path(__file__).resolve().parents[1].joinpath('examples/positive.ax').read_text())
    targets = [folder / name for name in ('serial', 'auto')]
    for i, target in enumerate(targets):
        src = '#define _POSIX_C_SOURCE 200809L\n' + kernel(plan, parallel=bool(i))
        build_native(src + HARNESS, target, parallel=bool(i))
    print('n,serial_first_us,serial_warm_us,auto_first_us,auto_warm_us')
    for n in (65536, 524288, 1048576, 2500003, 4194304, 8388608, 10000003):
        samples = [[], []]
        for trial in range(10):
            for i in (trial % 2, 1 - trial % 2):
                row = subprocess.check_output([targets[i], str(n)], text=True,
                                              env=dict(os.environ, OMP_DYNAMIC='FALSE'))
                samples[i].append(list(map(float, row.split())))
        print(n, *(round(median(col), 3) for rows in samples for col in zip(*rows)), sep=',')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(dir='.') as tmp:
        run(Path(tmp).resolve())
