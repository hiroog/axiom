"""Profile Axiom's interval endpoint component during real compiler builds."""
from contextlib import contextmanager
import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from _endpoint import main as installed
from bootstrap import (COMPONENTS, ROOT, build, compile_component, seed_endpoint,
                       verify_endpoints)
from frontend import parse_ir
from native import build_native, emit_c


@contextmanager
def worker(exe, profile=None):
    """Serve one endpoint request at a time without starting a process per call."""
    args = [exe, '--stream']
    if profile is not None:
        args += ['--profile', profile]
    with subprocess.Popen(args, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        def endpoint(case):
            proc.stdin.write(json.dumps(case) + '\n')
            proc.stdin.flush()
            line = proc.stdout.readline()
            if not line:
                raise ValueError('endpoint worker stopped before returning a result')
            return int(line)

        try:
            yield endpoint
        finally:
            proc.stdin.close()
        if proc.stdout.read() or proc.wait():
            raise ValueError('endpoint worker failed or returned extra data')


def check_components(endpoint, expected):
    for path, name in COMPONENTS:
        result = compile_component(name, False, endpoint=endpoint)
        if result.encode('utf-8') != expected[path]:
            raise ValueError(f'component changed after feedback: {name}')


def specialize(cases, endpoint):
    """Precompute repeated calls only. Never infer results for unseen inputs."""
    table = {}
    for case in dict.fromkeys(cases):
        value = endpoint(case)
        if value != seed_endpoint(case):
            raise ValueError(f'wrong specialized endpoint for {case}')
        table[case] = value

    def lookup(case):
        result = table.get(case)
        return installed(case) if result is None else result

    return lookup


def benchmark(methods, expected):
    # Include parsing, analysis and code generation of the component that calls
    # endpoint. Exclude one-time training, worker startup and verification.
    samples = {name: [] for name in methods}
    names = list(methods)
    for i in range(12):
        offset = i % len(names)
        for name in names[offset:] + names[:offset]:
            start = perf_counter_ns()
            for _ in range(20):
                result = compile_component('search_budget.ax', False, endpoint=methods[name])
                if result != expected:
                    raise ValueError(f'inconsistent output from {name}')
            samples[name].append((perf_counter_ns() - start) / 20000)
    return select(samples)


def select(samples):
    """Keep the incumbent unless a challenger wins consistently."""
    times = {name: median(values) for name, values in samples.items()}
    base = samples['installed']
    eligible = ['installed']
    for name, values in samples.items():
        wins = sum(v < 0.95 * b for v, b in zip(values, base, strict=True))
        if 4 * wins >= 3 * len(base) and times[name] < 0.95 * times['installed']:
            eligible.append(name)
    return times, min(eligible, key=times.get)


def experiment():
    expected = build()
    if any(path.read_bytes() != data for path, data in expected.items()):
        raise ValueError('installed compiler components differ from bootstrap')
    cases = []

    def record(case):
        cases.append(case)
        return installed(case)

    check_components(record, expected)
    if not cases:
        raise ValueError('no endpoint calls during compiler build')
    graph = parse_ir((ROOT/'endpoint.ax').read_text(encoding='utf-8'))
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        trainer, tuned, profile = (folder/name for name in ('trainer', 'tuned', 'run.axprof'))
        build_native(emit_c(graph, 'learn'), trainer)
        budget = compile_component('search_budget.ax', False)
        calls = 0
        with worker(trainer, profile) as train:
            def checked(case):
                nonlocal calls
                calls += 1
                result = train(case)
                if result != seed_endpoint(case):
                    raise ValueError('training endpoint mismatch')
                return result

            for _ in range(32):
                if compile_component('search_budget.ax', False, endpoint=checked) != budget:
                    raise ValueError('training changed generated code')
        code = emit_c(graph, use_profile=profile)
        build_native(code, tuned)
        profile.unlink()
        choice = next(line.strip() for line in code.splitlines() if '/* profile:' in line)
        with worker(tuned) as native:
            verify_endpoints(native)
            check_components(native, expected)
            cached = specialize(cases, native)
            verify_endpoints(cached)
            check_components(cached, expected)
            methods = {'installed': installed, 'native': native, 'cached': cached}
            times, selected = benchmark(methods, budget)
            # A local experiment must not silently replace installed modules.
            check_components(methods[selected], expected)
    return calls, len(set(cases)), choice, times, selected


if __name__ == '__main__':
    try:
        calls, distinct, choice, times, selected = experiment()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f'endpoint experiment failed: {error}')
    print(f'training calls={calls} distinct endpoints={distinct} {choice}')
    print('search_budget.ax median us/build:', *(f'{k}={v:.2f}' for k, v in times.items()))
    print(f'final verification={selected}, {len(COMPONENTS)} components identical, disk unchanged')
