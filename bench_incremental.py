"""Alternate revisions, timing full and incremental Python auto builds."""
from statistics import median
from time import perf_counter_ns

from axiom import emit
from frontend import parse_ir
from incremental import Session


def source(change, size=64):
    functions = [f'fn f{i}(n:int){{n*{i+1}+{int(i == change)}}}' for i in range(size)]
    body = '+'.join(f'f{i}(x)' for i in range(size))
    return '\n'.join(functions + ['fn main(x:int){' + body + '}'])


def long_suffix(size=2000):
    # The unchanged helper is still parsed and type-checked by full builds.
    body = '\n'.join(f'let v{i}=x+{i}' for i in range(size))
    suffix = f'\nfn helper(x:int){{\n{body}\nx\n}}'
    return ['fn main(x:int){x+1}' + suffix, 'fn main(x:int){x+10}' + suffix]


def measure(versions, repeats=31):
    session = Session()
    session.compile(versions[-1])
    full, delta = [], []
    for i in range(repeats):
        text = versions[i % len(versions)]
        # Rotate order independently of which revision is being compiled.
        for incremental in (True, False) if i % 4 < 2 else (False, True):
            start = perf_counter_ns()
            if incremental:
                result = session.compile(text)
                delta.append(perf_counter_ns()-start)
            else:
                code = emit(parse_ir(text).optimize(), 'auto', 1024)
                full.append(perf_counter_ns()-start)
        if code != result.code:
            raise ValueError('incremental output differs from full build')
    return (median(full)/1e6, median(delta)/1e6, len(result.rebuilt), len(result.reused),
            result.lexed_lines, result.reused_lines, len(result.reused_declarations),
            result.skipped_body_tokens)


if __name__ == '__main__':
    base = source(None)
    print('change,full_ms,incremental_ms,rebuilt,reused,lexed_lines,reused_lines,reused_declarations,skipped_body_tokens')
    for name, text in [('unchanged', base), ('one helper', source(5)),
                       ('longer line', base.replace('n*6+0', 'n*6+1000')),
                       ('main', base.replace('f0(x)', 'f0(x+1)')),
                       ('all', base.replace('n*', 'n+').replace('f0(x)', 'f0(x+1)'))]:
        print(name, *measure([text, base]), sep=',')
    print('long suffix', *measure(long_suffix(), repeats=9), sep=',')
