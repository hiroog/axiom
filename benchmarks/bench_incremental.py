"""Alternate revisions, timing full and incremental Python auto builds."""
import argparse
from statistics import median
from time import perf_counter_ns

from axiom import emit
from src.frontend import parse_ir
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


def diamond(size):
    suffix = long_suffix(size)[0].split('\n', 1)[1]
    return ('fn leaf(x:int){\n    x+1\n}\n'
            'fn a(x:int){leaf(x)*2}\n'
            'fn b(x:int){leaf(x)+3}\n'
            'fn main(x:int){a(x)+b(x)}\n' + suffix)


def multiline(size):
    src = long_suffix(size)[0]
    return src.replace('{x+1}', '{\n    let y=x+1\n    y*2\n}')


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


def measure_edit(source, offset, before, after, repeats=31):
    """Compare two warm sessions. Exclude JSON I/O and editor-side preparation."""
    whole, ranged = Session(), Session()
    whole.compile(source)
    ranged.compile(source)
    if not source.startswith(before, offset):
        raise ValueError('edit does not match source')
    changed = source[:offset] + after + source[offset + len(before):]
    expected = [emit(parse_ir(src).optimize(), 'auto', 1024) for src in (changed, source)]
    times = [[], []]
    for i in range(repeats):
        src, old, new = (changed, before, after) if i % 2 == 0 else (source, after, before)
        end = offset + len(old)
        for use_edit in ((0, 1) if i % 4 < 2 else (1, 0)):
            start = perf_counter_ns()
            result = ranged.edit(offset, end, new) if use_edit else whole.compile(src)
            times[use_edit].append(perf_counter_ns() - start)
            if result.code != expected[i % 2]:
                raise ValueError('edit output differs from full build')
    return tuple(median(t) / 1e6 for t in times)


def paired_changes(size, balanced):
    terms = '+'.join(f'gap(n+{i})' for i in range(size))
    src = ('fn a(x:int){x+5}\nfn b(x:int){x+2}\nfn gap(x:int){a(x)-b(x)}\n'
           'fn main(n:int){' + terms + '}')
    return [src, src.replace('x+5', 'x+105').replace('x+2', 'x+102' if balanced else 'x+103')]


def conditional_changes(size, equivalent):
    terms = '+'.join(f'abs(n+{i})' for i in range(size))
    expr = 'if x<0 {0-x} else {x}'
    src = 'fn abs(x:int){' + expr + '}\nfn main(n:int){' + terms + '}'
    other = 'if x>=0 {x} else {0-x}' if equivalent else 'if x>=2 {x} else {0-x}'
    return [src, src.replace(expr, other)]


def unreachable_changes(size, dead):
    terms = '+'.join(f'pick(n+{i})' for i in range(size))
    expr = 'if x>10 {if x>5 {100} else {200}} else {0}'
    src = 'fn pick(x:int){' + expr + '}\nfn main(n:int){' + terms + '}'
    return [src, src.replace('200' if dead else '100', '300')]


def caller_range_changes(size, dead):
    terms = '+'.join(f'safe(n+{i})' for i in range(size))
    src = ('fn pick(x:int){if x<0 {200} else {100}}\n'
           'fn abs(x:int){if x<0 {0-x} else {x}}\n'
           'fn safe(n:int){pick(abs(n))}\nfn main(n:int){' + terms + '}')
    return [src, src.replace('200' if dead else '100', '300')]


def offset_changes(size, dead):
    terms = '+'.join(f'next_value(n+{i})' for i in range(size))
    src = ('fn pick(x:int,y:int){if y>x {y+100} else {200}}\n'
           'fn next_value(n:int){pick(n,n+1)}\nfn main(n:int){' + terms + '}')
    return [src, src.replace('{200}' if dead else '+100}', '{300}' if dead else '+300}')]


def affine_changes(size, dead):
    terms = '+'.join(f'next_value(n+{i})' for i in range(size))
    src = ('fn pick(x:int,y:int){if y>x {y+100} else {200}}\n'
           'fn next_value(n:int){pick(n*2+3,n+n+5)}\nfn main(n:int){' + terms + '}')
    return [src, src.replace('{200}' if dead else '+100}', '{300}' if dead else '+300}')]


def quadratic_changes(size, dead):
    terms = '+'.join(f'next_value(n+{i})' for i in range(size))
    src = ('fn pick(x:int,y:int){if y>x {y+100} else {200}}\n'
           'fn next_value(n:int){pick(n*n+2*n,(n+1)*(n+1))}\nfn main(n:int){' + terms + '}')
    return [src, src.replace('{200}' if dead else '+100}', '{300}' if dead else '+300}')]


def square_changes(size, dead):
    terms = '+'.join(f'next_value(n+{i})' for i in range(size))
    src = ('fn pick(x:int,y:int){if y>x {y+100} else {200}}\n'
           'fn next_value(n:int){pick(n,n+n*n+1)}\nfn main(n:int){' + terms + '}')
    return [src, src.replace('{200}' if dead else '+100}', '{300}' if dead else '+300}')]


def vertex_changes(size, dead):
    terms = '+'.join(f'next_value(n+{i})' for i in range(size))
    src = ('fn pick(x:int,y:int){if y>x {y+100} else {200}}\n'
           'fn next_value(n:int){pick(6*n,n*n+10)}\nfn main(n:int){' + terms + '}')
    return [src, src.replace('{200}' if dead else '+100}', '{300}' if dead else '+300}')]


def coupled_changes(size, dead):
    terms = '+'.join(f'next_value(n+{i},n*2)' for i in range(size))
    src = ('fn pick(x:int,y:int){if y>x {y+100} else {200}}\n'
           'fn next_value(x:int,y:int){pick(2*x*y,x*x+y*y+1)}\nfn main(n:int){' + terms + '}')
    return [src, src.replace('{200}' if dead else '+100}', '{300}' if dead else '+300}')]


def multivariate_square_changes(size, dead):
    terms = '+'.join(f'next_value(n+{i},n*2,n-1)' for i in range(size))
    src = ('fn pick(x:int,y:int){if y>x {y+100} else {200}}\n'
           'fn next_value(x:int,y:int,z:int){pick(x*y+y*z+z*x,x*x+y*y+z*z+1)}\nfn main(n:int){' + terms + '}')
    return [src, src.replace('{200}' if dead else '+100}', '{300}' if dead else '+300}')]


def benchmark_builds():
    base = source(None)
    print('change,full_ms,incremental_ms,rebuilt,reused,lexed_lines,reused_lines,reused_declarations,skipped_body_tokens')
    for name, text in [('unchanged', base), ('one helper', source(5)),
                       ('longer line', base.replace('n*6+0', 'n*6+1000')),
                       ('main', base.replace('f0(x)', 'f0(x+1)')),
                       ('all', base.replace('n*', 'n+').replace('f0(x)', 'f0(x+1)'))]:
        print(name, *measure([text, base]), sep=',')
    print('long suffix', *measure(long_suffix(), repeats=9), sep=',')
    for size in (1, 32, 128):
        for balanced in (True, False):
            print(f'multivariate-square {size} dead={balanced}',
                  *measure(multivariate_square_changes(size, balanced)), sep=',')
            print(f'coupled {size} dead={balanced}',
                  *measure(coupled_changes(size, balanced)), sep=',')
            print(f'vertex {size} dead={balanced}',
                  *measure(vertex_changes(size, balanced)), sep=',')
            print(f'square {size} dead={balanced}',
                  *measure(square_changes(size, balanced)), sep=',')
            print(f'quadratic {size} dead={balanced}',
                  *measure(quadratic_changes(size, balanced)), sep=',')
            print(f'affine {size} dead={balanced}',
                  *measure(affine_changes(size, balanced)), sep=',')
            print(f'offset {size} dead={balanced}',
                  *measure(offset_changes(size, balanced)), sep=',')
            print(f'caller-range {size} dead={balanced}',
                  *measure(caller_range_changes(size, balanced)), sep=',')
            print(f'unreachable {size} dead={balanced}',
                  *measure(unreachable_changes(size, balanced)), sep=',')
            print(f'conditional {size} equivalent={balanced}',
                  *measure(conditional_changes(size, balanced)), sep=',')
            print(f'paired {size} balanced={balanced}',
                  *measure(paired_changes(size, balanced)), sep=',')


def semantic_source(size):
    terms = '+'.join(f'double(x+{i})' for i in range(size))
    return 'fn double(x:int){x*2}\nfn main(x:int){' + terms + '}'


def two_inputs(size):
    terms = '+'.join(f'square(x,{i})' for i in range(size))
    return 'fn square(x:int,y:int){(x+y)*(x+y)}\nfn main(x:int){' + terms + '}'


def cross_function(size):
    terms = '+'.join(f'f(x,{i})' for i in range(size))
    return ('fn square(x:int){x*x}\nfn f(x:int,y:int){square(x+y)}\n'
            'fn main(x:int){' + terms + '}')


def cancellation(size):
    terms = '+'.join(f'diff(n+{i})' for i in range(size))
    return ('fn shift(x:int){x+1}\nfn diff(x:int){shift(x+1)-shift(x)}\n'
            'fn main(n:int){' + terms + '}')


def benchmark_edits():
    base = source(None)
    print('change,session_compile_ms,session_edit_ms')
    for size in (1, 32, 128):
        src = semantic_source(size)
        for expr in ('x+x', 'x*3'):
            print(f'{size} calls to {expr}',
                  *measure_edit(src, src.index('x*2'), 'x*2', expr), sep=',')
        square = '(x+1)*(x+1)'
        src = src.replace('double', 'square').replace('x*2', square)
        for expr in ('x*x+2*x+1', 'x*x+2*x+2', 'let y=x+1; y*y', 'let y=x+2; y*y'):
            print(f'{size} square calls to {expr}',
                  *measure_edit(src, src.index(square), square, expr), sep=',')
        src = two_inputs(size)
        square = '(x+y)*(x+y)'
        for expr in ('x*x+2*x*y+y*y', 'x*x-2*x*y+y*y'):
            print(f'{size} two-input calls to {expr}',
                  *measure_edit(src, src.index(square), square, expr), sep=',')
        src = cross_function(size)
        call = 'square(x+y)'
        for expr in ('x*x+2*x*y+y*y', 'x*x-2*x*y+y*y'):
            print(f'{size} cross-function calls to {expr}',
                  *measure_edit(src, src.index(call), call, expr), sep=',')
        src = cancellation(size)
        for expr in ('x+2', 'x*2'):
            print(f'{size} difference calls with {expr}',
                  *measure_edit(src, src.index('x+1'), 'x+1', expr), sep=',')
    long = long_suffix()[0]
    for name, src, offset, old, new in [
            ('helper', base, base.index('n*6+0') + 4, '0', '1'),
            ('long suffix', long, long.index('+1') + 1, '1', '10'),
            ('long prefix', long, long.index('x+1999') + 2, '1999', '2000')]:
        print(name, *measure_edit(src, offset, old, new), sep=',')
    for size in (200, 2000, 8000):
        src = diamond(size)
        print(f'diamond {size} bindings',
              *measure_edit(src, src.index('+1') + 1, '1', '10'), sep=',')
        src = multiline(size)
        print(f'multiline {size} bindings',
              *measure_edit(src, src.index('+1') + 1, '1', '10'), sep=',')
    for size in (200, 8000):
        src = long_suffix(size)[0]
        print(f'suffix {size} bindings', *measure_edit(src, src.index('+1') + 1, '1', '10'),
              sep=',')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--edit', action='store_true', help='compare full-source and range updates')
    if parser.parse_args().edit:
        benchmark_edits()
    else:
        benchmark_builds()
