"""Contiguous integer ranges. All arithmetic after input validation is exact."""
from dataclasses import dataclass, replace
from math import gcd
import re

from src.conditions import render, scalar_lowering
from src.polynomial import X, antidifference, combine, compose, display, horner, shift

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


# Each endpoint is an i32 literal or the sum of two i32 values.
MIN_BOUND, MAX_BOUND = -(2**32), 2**32


@dataclass(frozen=True)
class Progression:
    """Values x = step*k + residue in a clipped half-open source range."""
    base: int
    lo: int = MIN_BOUND
    hi: int = MAX_BOUND
    residue: int = 0
    step: int = 1

    @property
    def empty(self):
        return self.lo + (self.residue - self.lo) % self.step >= self.hi

    def clip(self, op, value):
        lo, hi = self.lo, self.hi
        if op in ('>', '>=', '=='):
            lo = max(lo, value + (op == '>'))
        if op in ('<', '<=', '=='):
            hi = min(hi, value + (op != '<'))
        return replace(self, lo=lo, hi=hi)

    def intersect(self, modulus, target):
        # Solve step*k = target - residue (mod modulus) for the index k.
        if self.empty:
            return self
        common = gcd(self.step, modulus)
        delta = target - self.residue
        if delta % common:
            return replace(self, hi=self.lo)
        period = modulus // common
        if period == 1:
            return self
        k = (delta // common * pow(self.step // common, -1, period)) % period
        step = self.step * period
        residue = self.residue + self.step * k
        # Once at most one value fits, keep a singleton interval instead of
        # growing the combined step and subsequent polynomial coefficients.
        if step >= self.hi - self.lo:
            first = self.lo + (residue - self.lo) % step
            return Progression(self.base, first, min(self.hi, first + 1))
        return replace(self, step=step, residue=residue)

    def bounds(self):
        lo, hi = f'lo{self.base}', f'hi{self.base}'
        if self.lo != MIN_BOUND:
            lo = f'max({lo}, {self.lo})'
        if self.hi != MAX_BOUND:
            hi = f'min({hi}, {self.hi})'
        if self.step == 1:
            return lo, hi
        offset = self.step - 1 - self.residue
        return tuple(f'({end} + {offset}) // {self.step}' for end in (lo, hi))


def analyze(graph):
    return _analyze(graph)[:2]


def _analyze(graph):
    """Keep a polynomial per array and fold linear combinations per source."""
    live = graph.live()
    arrays, totals, progressions = {}, {}, {}
    for i, node in enumerate(graph.values):
        if i not in live:
            continue
        if node.kind == 'range':
            progressions[i] = Progression(i)
            arrays[i] = (i, X)
        elif node.kind in ('clip', 'residue'):
            parent = progressions[node.inputs[0]]
            if node.kind == 'clip':
                seq = parent.clip(node.stage.op, node.stage.value)
            else:
                seq = parent.intersect(node.count, node.integer)
            progressions[i] = seq
            arrays[i] = (i, (seq.residue, seq.step))
        elif node.kind == 'map':
            src, poly = arrays[node.inputs[0]]
            arrays[i] = (src, compose(node.stage.polynomial.coeffs, poly))
        elif node.kind == 'sum':
            totals[i] = arrays[node.inputs[0]]
        elif node.kind in ('+', '-'):
            left, right = node.inputs
            if left in totals and right in totals:
                src, a = totals[left]
                other, b = totals[right]
                if src == other:
                    totals[i] = (src, combine(a, node.kind, b))
    return arrays, totals, progressions


def shifted_sum(q, bounds):
    lo, hi = bounds
    def substitute(bound):
        shifted = shift(q, bound.offset)
        return shifted if bound.dynamic else (shifted[0],) + (0,) * (len(q)-1)
    return tuple(b - a for b, a in zip(substitute(hi), substitute(lo)))


def explain_range(graph):
    arrays, totals, progressions = _analyze(graph)
    rows = []
    for i, (src, poly) in totals.items():
        source = graph.values[src]
        if progressions[src].empty:
            rows.append(f'%{i}: 0 (empty intersection)')
            continue
        if source.kind in ('clip', 'residue'):
            rows.append(f'%{i}: sum({display(poly, "k")}) for x = '
                        f'{display(arrays[src][1], "k")} in %{src} (closed-form)')
            continue
        if len(poly) <= 2:
            continue
        q, d = antidifference(poly)
        result = shifted_sum(q, graph.values[src].bounds)
        rows.append(f'%{i}: sum({display(poly, "x")}) = ({display(result, "input")}) / {d}'
                    f' if %{src} is nonempty else 0')
    return rows


def exact_affine(graph):
    """Derive a cheaper constant or affine expression over mathematical integers."""
    if not graph.unbounded or graph.arity != 1 or len(graph.values) > 256:
        return None
    polys = {0: X}
    live = graph.live()
    ops = 0
    for i, node in enumerate(graph.values):
        if not i or i not in live:
            continue
        if node.kind == 'literal':
            polys[i] = (node.integer,)
        elif node.kind in ('+', '-', '*'):
            a, b = node.inputs
            try:
                polys[i] = combine(polys[a], node.kind, polys[b])
            except ValueError:
                # The polynomial budget bounds compilation, never the answer.
                return None
            ops += 1
        else:
            return None
    result = polys[graph.result]
    if len(result) > 2 or any(c.bit_length() > 512 for c in result):
        return None
    cost = 0 if len(result) == 1 else int(result[1] != 1) + int(result[0] != 0)
    return result if cost < ops else None


def lower_range(graph, mode):
    closed = graph.strategy(mode) in ('closed-form', 'exact')
    trees = {}
    if closed:
        graph, trees, _ = scalar_lowering(graph)
    if closed and graph.unbounded:
        affine = exact_affine(graph)
        if affine is not None:
            return 'def main(data):\n    return ' + horner(affine, 'data')
    live = graph.live()
    arrays, totals, progressions = _analyze(graph)
    summed_sources = {src for src, _ in totals.values() if not progressions[src].empty}
    bases = {progressions[src].base for src in summed_sources}
    lines = ['def main(data):']
    cached = {}

    def term(idx):
        if idx < graph.arity:
            return 'data' if graph.arity == 1 else f'data[{idx}]'
        if not closed or idx not in totals:
            return f'v{idx}'
        src, poly = totals[idx]
        if progressions[src].empty:
            return '0'
        if (src, poly) in cached:
            return cached[src, poly]
        if len(poly) <= 2:
            # Preserve the compact arithmetic-series path for affine maps.
            key = (src, X)
            if key not in cached:
                lines.append(f'    s{src} = n{src} * (lo{src} + hi{src} - 1) // 2')
                cached[key] = f's{src}'
            a = poly[1] if len(poly) == 2 else 0
            b = poly[0]
            if not a:
                return f'({b} * n{src})'
            if not b:
                return f's{src}' if a == 1 else f'({a} * s{src})'
            return f'({a} * s{src} + {b} * n{src})'
        q, d = antidifference(poly)
        if graph.values[src].kind in ('clip', 'residue'):
            # Clipped or rounded bounds are not polynomials in the input.
            expr = f'({horner(q, f"hi{src}")} - {horner(q, f"lo{src}")})'
        else:
            numerator = shifted_sum(q, graph.values[src].bounds)
            expr = horner(numerator, 'data')
        lines.append(f'    v{idx} = {expr} // {d} if n{src} else 0')
        cached[src, poly] = f'v{idx}'
        return f'v{idx}'

    for i, node in enumerate(graph.values):
        if i < graph.arity or i not in live:
            continue
        if node.kind == 'literal':
            lines.append(f'    v{i} = {node.integer}')
        elif node.kind == 'range' and (not closed or i in bases):
            lo, hi = (b.render('data') for b in node.bounds)
            lines.extend([f'    lo{i} = {lo}', f'    hi{i} = {hi}'])
        elif node.kind in ('clip', 'residue') and closed and i in summed_sources:
            lo, hi = progressions[i].bounds()
            lines.extend([f'    lo{i} = {lo}', f'    hi{i} = {hi}'])
        elif node.kind == 'sum' and not closed:
            # Keep the original arithmetic and stage order for comparison.
            cursor = node.inputs[0]
            steps = []
            while graph.values[cursor].kind != 'range':
                step = graph.values[cursor]
                if step.kind == 'residue':
                    steps.append(f'        if x % {step.count} != {step.integer}: continue')
                elif step.kind == 'clip':
                    steps.append(f'        if not (x {step.stage.op} {step.stage.value}): continue')
                else:
                    steps.append('        x = ' + step.stage.polynomial.text)
                cursor = step.inputs[0]
            lines.extend([f'    v{i} = 0', f'    for x in range(lo{cursor}, hi{cursor}):'])
            lines.extend(reversed(steps))
            lines.append(f'        v{i} += x')
        elif node.kind == 'if':
            lines.append(f'    v{i} = {render(node, term, closed, tree=trees.get(i))}')
        elif node.kind in ('+', '-', '*') and not (closed and i in totals):
            left, right = node.inputs
            lines.append(f'    v{i} = {term(left)} {node.kind} {term(right)}')
        if closed and i in summed_sources:
            lines.append(f'    n{i} = max(0, hi{i} - lo{i})')
    lines.append(f'    return {term(graph.result)}')
    return '\n'.join(lines)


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
