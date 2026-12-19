"""Contiguous integer ranges. All arithmetic after input validation is exact."""
from dataclasses import dataclass
import re

BOUND = r'(?:[A-Za-z_]\w*(?:\s*[+-]\s*[0-9]+)?|-?[0-9]+)'
RANGE = re.compile(rf'range\s*\(\s*({BOUND})\s*,\s*({BOUND})\s*\)\s*', re.ASCII)


@dataclass(frozen=True)
class Bound:
    dynamic: bool
    offset: int

    def render(self, arg):
        if not self.dynamic:
            return str(self.offset)
        if not self.offset:
            return arg
        op = '+' if self.offset > 0 else '-'
        return f'({arg} {op} {abs(self.offset)})'


def endpoint(text, resolve):
    compact = ''.join(text.split())
    match = re.fullmatch(r'([A-Za-z_]\w*)([+-][0-9]+)?', compact, re.ASCII)
    if match and resolve(match[1]) != 0:
        raise ValueError('range bound requires the i32 argument or an alias')
    digits = (match[2] or '0') if match else compact
    if len(digits.lstrip('+-')) > 10 or not -(2**31) <= int(digits) < 2**31:
        raise ValueError('range bound literal must fit i32')
    return Bound(bool(match), int(digits))


def lower_range(graph, mode):
    """Track each array as (source range, scale, offset), including shared uses."""
    closed = graph.strategy(mode) == 'closed-form'
    live = graph.live()
    arrays = {}
    expressions = {}
    totals = {}
    lines = ['def main(data):']
    for i, node in enumerate(graph.values):
        if i == 0 or i not in live:
            continue
        if node.kind == 'range':
            lo, hi = (b.render('data') for b in node.bounds)
            lines.extend([f'    lo{i} = {lo}', f'    hi{i} = {hi}'])
            if closed:
                lines.extend([f'    n{i} = max(0, hi{i} - lo{i})',
                              f'    s{i} = n{i} * (lo{i} + hi{i} - 1) // 2'])
            arrays[i] = (i, 1, 0)
            if not closed:
                expressions[i] = 'x'
        elif node.kind == 'map':
            src, a, b = arrays[node.inputs[0]]
            op, k = node.stage.op, node.stage.value
            if not closed:
                node.stage.infer('int')
                expressions[i] = f'({expressions[node.inputs[0]]} {op} {k})'
            if op == '*':
                a, b = a*k, b*k
            else:
                b += k if op == '+' else -k
            arrays[i] = (src, a, b)
        elif node.kind == 'sum':
            src, a, b = arrays[node.inputs[0]]
            if closed:
                totals[i] = (src, a, b)
            else:
                expr = expressions[node.inputs[0]]
                lines.append(f'    v{i} = sum({expr} for x in range(lo{src}, hi{src}))')
        elif node.kind in ('+', '-', '*'):
            left, right = node.inputs
            if closed and node.kind != '*' and left in totals and right in totals:
                src, a, b = totals[left]
                other, c, d = totals[right]
                if src == other:
                    sign = 1 if node.kind == '+' else -1
                    totals[i] = (src, a + sign*c, b + sign*d)
                    continue
            lines.append(f'    v{i} = {term(left, totals)} {node.kind} {term(right, totals)}')
        else:
            raise ValueError('operation cannot be reduced to an arithmetic series')
    lines.append(f'    return {term(graph.result, totals)}')
    return '\n'.join(lines)


def term(idx, totals):
    if idx not in totals:
        return f'v{idx}'
    src, a, b = totals[idx]
    if not b:
        return f's{src}' if a == 1 else f'({a} * s{src})'
    return f'({a} * s{src} + {b} * n{src})'


def benchmark(graph, compile_fn):
    from statistics import median
    from timeit import repeat

    fast = compile_fn(graph, 'auto')
    reference = compile_fn(graph, 'staged')
    bounds = [node.bounds for i, node in enumerate(graph.values)
              if node.kind == 'range' and i in graph.live()]
    print('input,staged_us,closed_form_us')
    for n in (10, 1000, 100000, 1000000):
        # Avoid surprise billion-element loops for custom endpoints.
        work = 0
        for pair in bounds:
            lo, hi = (int(b.dynamic) * n + b.offset for b in pair)
            work += max(0, hi - lo)
        if work > 2000000:
            print(f'{n},skipped,skipped')
            continue
        if fast(n) != reference(n):
            raise RuntimeError('range sum mismatch')
        times = []
        for fn, loops in [(reference, max(1, 10000 // max(1, work))), (fast, 10000)]:
            elapsed = median(repeat(lambda: fn(n), number=loops, repeat=5))
            times.append(f'{elapsed * 1e6 / loops:.4f}')
        print(n, *times, sep=',')
