"""Measure non-overlapping stages of the Python auto compiler."""
import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter_ns

from axiom import emit, lower_python, package_python
from src.lexer import compiler_tokens, symbols
from src.signatures import signatures
from src.frontend import build_ir, parse_ir, read_declarations

STAGES = ('declarations', 'bodies', 'optimize', 'lower', 'package')
SPLIT = ('lex', 'signatures', *STAGES[1:])


def measure(source, clock=perf_counter_ns, *, split=False):
    start = clock()
    if split:
        priority = symbols(False)
        tokens = list(compiler_tokens(source))
        scanned = clock()
        bodies = {}
        functions = signatures(source, bodies=bodies, tokens=tokens)
        declarations = functions, bodies, priority
    else:
        declarations = read_declarations(source)
    t1 = clock()
    graph = build_ir(source, *declarations)
    t2 = clock()
    plan = graph.optimize()
    t3 = clock()
    impl = lower_python(plan, 'auto', 1024)
    t4 = clock()
    code = package_python(plan, 'auto', impl)
    end = clock()
    stamps = ((start, scanned) if split else (start,)) + (t1, t2, t3, t4, end)
    return code, tuple(b-a for a, b in zip(stamps, stamps[1:]))


def summarize(rows, stages=STAGES):
    times = dict(zip(stages, map(median, zip(*rows)), strict=True))
    total = sum(times.values())
    top = max(times, key=times.get)
    return dict(median_ns=median(map(sum, rows)), stages_ns=times, top=top,
                share=times[top]/total if total else 0)


def profile(paths, repeats=11, *, split=False):
    stages = SPLIT if split else STAGES
    if not paths or repeats < 1:
        raise ValueError('expected sources and a positive repeat count')
    sources = [path.read_bytes().decode('utf-8') for path in paths]
    expected = [emit(parse_ir(s).optimize(), 'auto', 1024) for s in sources]
    rows = [[] for _ in sources]
    totals = []
    for r in range(repeats):
        sums = [0]*len(stages)
        for offset in range(len(sources)):
            i = (offset+r) % len(sources)
            code, elapsed = measure(sources[i], split=split)
            if code != expected[i]:
                raise ValueError(f'generated code differs for {paths[i]}')
            rows[i].append(elapsed)
            sums = [a+b for a, b in zip(sums, elapsed)]
        totals.append(sums)
    return dict(repeats=repeats, aggregate=summarize(totals, stages),
                files=[dict(path=str(path), **summarize(samples, stages))
                       for path, samples in zip(paths, rows)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sources', nargs='+', type=Path)
    parser.add_argument('--repeat', type=int, default=11)
    parser.add_argument('--split-declarations', action='store_true',
                        help='buffer tokens to measure lexing and signatures separately')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    try:
        report = profile(args.sources, args.repeat, split=args.split_declarations)
    except (OSError, ValueError, RecursionError) as error:
        parser.error(str(error))
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return
    print('Python auto | median us | ' + ' '.join(report['aggregate']['stages_ns']) + ' | largest stage')
    for row in report['files'] + [report['aggregate']]:
        times = ' '.join(f'{v/1000:.2f}' for v in row['stages_ns'].values())
        print(f"{row.get('path', 'TOTAL')} | {row['median_ns']/1000:.2f} | {times} | "
              f"{row['top']} {row['share']:.1%}")


if __name__ == '__main__':
    main()
