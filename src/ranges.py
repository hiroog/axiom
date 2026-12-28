"""Integer ranges. All arithmetic after input validation is exact."""
from dataclasses import dataclass, replace
from math import gcd
import re

from src.conditions import render, scalar_lowering
from src.polynomial import X, antidifference, combine, compose, display, horner, shift

BOUND = r'(?:[A-Za-z_]\w*(?:\s*[+-]\s*[0-9]+)?|-?[0-9]+)'
RANGE = re.compile(rf'range\s*\(\s*({BOUND})\s*,\s*({BOUND})\s*'
                   r'(?:,\s*(-?[0-9]+)\s*)?\)\s*', re.ASCII)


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


MAX_SERIES = 64


def _filter_series(terms, node):
    """Intersect each signed series, subtracting the match for exclusions."""
    clip = node.kind == 'clip'
    exclude = node.stage.op == '!=' if clip else node.kind == 'exclude'
    result = terms.copy() if exclude else {}
    for seq, weight in terms.items():
        if clip:
            match = seq.clip('==' if exclude else node.stage.op, node.stage.value)
        else:
            match = seq.intersect(node.count, node.integer)
        if not match.empty:
            result[match] = result.get(match, 0) + (-weight if exclude else weight)
    result = {seq: weight for seq, weight in result.items() if weight}
    if len(result) > MAX_SERIES:
        raise ValueError(f'range filter exceeds {MAX_SERIES} series; use staged mode')
    return result


def analyze(graph):
    return _analyze(graph)[:2]


def _analyze(graph):
    """Keep a polynomial per array and fold linear combinations per source."""
    live = graph.live()
    # A pure map changes values but never the number of elements. Compose
    # polynomials only along paths that depend on the element values.
    needed = {graph.values[i].inputs[0] for i in live
              if graph.values[i].kind in ('sum', 'min', 'max', 'nth')}
    for i in reversed(range(len(graph.values))):
        if i in needed and graph.values[i].kind in ('map', 'skip', 'take'):
            needed.add(graph.values[i].inputs[0])
    arrays, totals, progressions = {}, {}, {}
    for i, node in enumerate(graph.values):
        if i not in live:
            continue
        if node.kind == 'range':
            progressions[i] = {Progression(i): 1}
            arrays[i] = (i, X)
        elif node.kind in ('clip', 'residue', 'exclude'):
            progressions[i] = _filter_series(progressions[node.inputs[0]], node)
            # Keep maps in x until each progression supplies its own x = m*k+r.
            arrays[i] = (i, X)
        elif node.kind in ('skip', 'take'):
            src, poly = arrays[node.inputs[0]]
            progressions[i] = progressions[src]
            arrays[i] = (i, poly)
        elif node.kind == 'map':
            src, poly = arrays[node.inputs[0]]
            arrays[i] = (src, compose(node.stage.polynomial.coeffs, poly) if i in needed else None)
        elif node.kind == 'sum':
            totals[i] = arrays[node.inputs[0]]
        elif node.kind == 'count':
            src, _ = arrays[node.inputs[0]]
            totals[i] = (src, (1,))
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
    windows = _windows(graph, arrays)
    selections = _selections(graph, arrays)
    fusion = _fusion_plan(graph, arrays, progressions, windows)
    count_windows = _count_windows(windows, totals, selections)
    for i, (src, start, stop) in windows.items():
        end = 'end' if stop is None else stop
        rows.append(f'%{i}: ranks [{start}, {end}) of %{src} in input order')
    if fusion:
        when = 'bounded' if fusion.test is None else f'source length <= {fusion.cost.limit}'
        rows.append(f'auto: {when} -> fused loop for ' +
                    ', '.join(f'%{i}' for i in fusion.ops))
        if fusion.branches:
            roots = {root for root, _, _ in fusion.branches.values()}
            rows.append(f'auto: {len(fusion.branches)} branches, position counters = {len(roots)}')
        if fusion.test is None:
            # No rank lookup is emitted when the loop is always bounded.
            return rows
    for i, (src, poly) in selections.items():
        terms = progressions[src]
        method = 'binary search by count' if len(terms) > 1 else 'direct indexing'
        if not terms:
            method = 'empty range'
        elif len(poly) == 1:
            method = 'length check only'
        node = graph.values[i]
        value = display(poly, 'x')
        operation = f'nth({node.count}) of {value}' if node.kind == 'nth' else f'{node.kind}({value})'
        rows.append(f'%{i}: {operation} in %{src} ({method})')
    for i, (src, poly) in totals.items():
        source = graph.values[src]
        if not progressions[src]:
            rows.append(f'%{i}: 0 (empty intersection)')
            continue
        if src in windows:
            operation = 'count' if graph.values[i].kind == 'count' else f'sum({display(poly, "x")})'
            method = 'clamped count' if src in count_windows else 'range bounds'
            rows.append(f'%{i}: {operation} over slice %{src} ({method})')
            continue
        if source.kind != 'range' or source.stride != 1:
            parts = []
            for seq, weight in progressions[src].items():
                formula = display((seq.residue, seq.step), 'k')
                domain = f'%{seq.base}'
                if (seq.lo, seq.hi) != (MIN_BOUND, MAX_BOUND):
                    domain += f' intersect [{seq.lo}, {seq.hi})'
                operation = 'count' if graph.values[i].kind == 'count' else f'sum({display(poly, "x")})'
                parts.append(f'{weight:+d} * {operation} for x = {formula} in {domain}')
            rows.append(f'%{i}: ' + ' '.join(parts) + ' (closed-form)')
            continue
        if graph.values[i].kind == 'count':
            rows.append(f'%{i}: count(%{src}) = max(0, stop - start) (closed-form)')
            continue
        if len(poly) <= 2:
            continue
        q, d = antidifference(poly)
        result = shifted_sum(q, graph.values[src].bounds)
        rows.append(f'%{i}: sum({display(poly, "x")}) = ({display(result, "input")}) / {d}'
                    f' if %{src} is nonempty else 0')
    users = {}
    for i, (src, poly) in selections.items():
        if progressions[src] and len(poly) > 1:
            root = windows[src][0] if src in windows else src
            users.setdefault(root, []).append(f'%{i}')
    for root, consumers in users.items():
        if len(consumers) > 1:
            rows.append(f'auto: shared rank lookup for %{root} -> ' + ', '.join(consumers))
    for _, limit, action, maps in _short_paths(graph, totals, progressions, windows):
        if maps is not None and any(graph.values[i].kind == 'map' for i in graph.live()):
            rows.append('auto: after slicing, add ' + (' then '.join(maps) or 'x'))
        if action == 'bounded staged':
            rows.append(f'auto: take satisfied within {limit} source items or end -> staged')
        else:
            rows.append(f'auto: source length <= {limit} -> {action}')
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


def _emit_indices(lines, label, seq, base, need_end):
    """Intersect x = r + m*k with the stride anchored at the original start."""
    lo, hi = seq.bounds()
    lines.extend([f'    lo{label} = {lo}', f'    hi{label} = {hi}'])
    stride = abs(base.stride)
    common = gcd(seq.step, stride)
    period = stride // common
    if stride == 1:
        lines.append(f'    n{label} = max(0, hi{label} - lo{label})')
        return 1

    # m*k = start - r (mod stride). The start may depend on the input.
    start = base.bounds[0].render('data')
    delta = f'({start} - {seq.residue})'
    if period > 1 and not (base.stride > 0 and seq.lo == MIN_BOUND and seq.step == 1):
        inverse = pow(seq.step // common, -1, period)
        phase = f'({delta} // {common} * {inverse})'
        lines.append(f'    lo{label} += ({phase} - lo{label}) % {period}')
    count = f'max(0, (hi{label} - lo{label} + {period-1}) // {period})'
    if common > 1:
        count = f'0 if {delta} % {common} else {count}'
    lines.append(f'    n{label} = {count}')
    # Use the first excluded index on this progression for telescoping sums.
    if need_end:
        lines.append(f'    hi{label} = lo{label} + n{label} * {period}')
    return period


def _selections(graph, arrays):
    result = {}
    live = graph.live()
    for i, node in enumerate(graph.values):
        if i in live and node.kind in ('min', 'max', 'nth'):
            src, poly = arrays[node.inputs[0]]
            if node.kind != 'nth' and len(poly) > 3:
                raise ValueError('min/max above degree 2 require staged mode')
            result[i] = src, poly
    return result


def _emit_ranks(lines, graph, src, terms, indices, *, size_only=False):
    """Emit the size and, for signed unions, a rank-to-value lookup."""
    counts, prefixes = [], []
    base = next(iter(terms)).base
    # If every term spans the original interval and the stride is compatible
    # with every residue, its prefix is already in [0, n] inside that interval.
    full = (not size_only and len(terms) > 1
            and all(seq.lo == MIN_BOUND and seq.hi == MAX_BOUND
                    and gcd(seq.step, graph.values[base].stride) == 1 for seq in terms))
    for j, (seq, weight) in enumerate(terms.items()):
        label, period = indices[src, j]
        counts.append(f'({weight} * n{label})')
        if size_only:
            continue
        first = f'(lo{label} * {seq.step} + {seq.residue})'
        jump = seq.step * period
        count = f'((x - {first}) // {jump} + 1)'
        if not full:
            count = f'min(n{label}, max(0, {count}))'
        prefixes.append(f'({weight} * {count})')
    lines.append(f'    size{src} = ' + ' + '.join(counts))
    if size_only:
        return
    # A single progression has constant-time indexing. After exclusions the
    # signed prefix counts still add up to a monotone count of actual elements.
    if len(terms) > 1:
        # Every candidate lies in the normalized source interval, including
        # descending ranges. Keep the sentinel for a cut after the last item.
        lines.append(f'    def prefix{src}(x):')
        if full:
            # A quadratic vertex, unlike a binary search probe, can lie outside.
            lines.extend([f'        if x < lo{base}: return 0',
                          f'        if x >= hi{base}: return size{src}'])
        lines.extend(['        return ' + ' + '.join(prefixes),
                      f'    def select{src}(rank):',
                      f'        if rank >= size{src}: return {MAX_BOUND}',
                      f'        left, right = lo{base}, hi{base} - 1'])
        if full:
            # On a span of W integers each periodic term's prefix at length t
            # differs from t*n/W by less than one (rounding at both ends
            # uses the same phase). Sum absolute weights to bound the error.
            error = sum(abs(weight) for weight in terms.values())
            lines.extend([f'        if size{src} > {2*error}:',
                          '            span = right - left + 1',
                          f'            right = min(right, left + (rank + {error}) * span // size{src})',
                          f'            left += max(0, (rank - {error}) * span // size{src})'])
        lines.extend(['        while left < right:',
                      '            mid = (left + right) // 2',
                      f'            if prefix{src}(mid) > rank:',
                      '                right = mid',
                      '            else:',
                      '                left = mid + 1',
                      '        return left'])

    return first, jump


def _windows(graph, arrays):
    """Compose slices as half-open ranks, commuting through pure maps."""
    windows = {}
    for i, node in enumerate(graph.values):
        if i not in arrays or node.kind not in ('skip', 'take'):
            continue
        parent, _ = arrays[node.inputs[0]]
        src, start, stop = windows.get(parent, (parent, 0, None))
        cut = start + node.count
        if stop is not None:
            cut = min(cut, stop)
        if node.kind == 'skip':
            start = cut
        else:
            stop = cut
        windows[i] = src, start, stop
    return windows


def _count_windows(windows, totals, selections):
    values_needed = {src for src, poly in totals.values() if len(poly) > 1}
    values_needed.update(src for src, poly in selections.values() if len(poly) > 1)
    return windows.keys() - values_needed


def _emit_window(lines, graph, i, window, terms, indices, points, *, selected, summed):
    src, start, stop = window
    size = f'size{src}'
    lo = f'min({size}, {start})'
    hi = f'min({size}, {stop})' if stop is not None else size
    if graph.values[next(iter(terms)).base].stride < 0:
        lo, hi = f'{size} - {hi}', f'{size} - {lo}'
    if selected or not summed:
        end = size if stop is None else f'min({size}, {stop})'
        lines.append(f'    size{i} = max(0, {end} - {start})')
    if selected:
        # Window ranks are relative to its lowest x, even on descending input.
        lines.append(f'    offset{i} = {lo}')
        lo = f'offset{i}'
    if not summed:
        return
    # Convert the two ranks once, then clip every signed term to the same
    # value interval. Slicing the positive and negative terms separately
    # would select the wrong values whenever an excluded element intervenes.
    if len(terms) > 1:
        lines.extend([f'    left{i} = select{src}({lo})', f'    right{i} = select{src}({hi})'])
        points[i, '0'] = f'left{i}'
    else:
        lines.extend([f'    left{i} = {lo}', f'    right{i} = {hi}'])
    for j, seq in enumerate(terms):
        parent, period = indices[src, j]
        label = f'{i}_{j}'
        first = f'(lo{parent} * {seq.step} + {seq.residue})'
        jump = seq.step * period
        for end, edge in (('lo', 'left'), ('hi', 'right')):
            offset = f'{edge}{i}'
            if len(terms) > 1:
                offset = f'min(n{parent}, max(0, ({offset} - {first} + {jump-1}) // {jump}))'
            lines.append(f'    {end}{label} = lo{parent} + {offset} * {period}')
        lines.append(f'    n{label} = (hi{label} - lo{label}) // {period}')
        indices[i, j] = label, period


def _emit_selection(lines, graph, i, src, poly, terms, ranks, windows, points, checked):
    """Select by zero-based rank in the filtered set, before applying the map."""
    node = graph.values[i]
    kind = node.kind
    index = node.count if kind == 'nth' else 0
    reason = f'nth({index}) out of range' if kind == 'nth' else f'{kind}() on empty range'
    error = f"raise ValueError('{reason}')"
    if not terms:
        lines.append(f'    {error}')
        return
    # A preceding successful selection proves all smaller ranks exist.
    # Keep the first failing operation's message in source order.
    if index > checked.get(src, -1):
        lines.append(f'    if size{src} <= {index}: {error}')
        checked[src] = index
    if len(poly) == 1:
        lines.append(f'    v{i} = {poly[0]}')
        return
    root = windows[src][0] if src in windows else src
    first, jump = ranks[root]
    offset = f'offset{src}' if src in windows else None

    def at(rank, suffix):
        key = src, rank
        if key not in points:
            absolute = f'{offset} + ({rank})' if offset else rank
            x = (f'select{root}({absolute})' if len(terms) > 1 else
                 f'({first} + ({absolute}) * {jump})')
            name = f'point{i}_{suffix}'
            lines.append(f'    {name} = {x}')
            points[key] = name
        return horner(poly, points[key])

    low, high = '0', f'size{src} - 1'
    if kind == 'nth':
        # Selection works in ascending x, while nth follows the input order.
        base = graph.values[next(iter(terms)).base]
        rank = str(index) if base.stride > 0 else (high if index == 0 else f'{high} - {index}')
        answer = at(rank, 'nth')
    elif len(poly) == 2:
        answer = at(high if (kind == 'max') == (poly[1] > 0) else low, 'end')
    else:
        # For an interior extremum, check the neighbors of the vertex.
        if (kind == 'min') == (poly[2] > 0):
            vertex = -poly[1] // (2 * poly[2])
            count = (f'prefix{root}({vertex})' if len(terms) > 1 else
                     f'({vertex} - {first}) // {jump} + 1')
            if offset:
                count = f'({count}) - {offset}'
            if offset or len(terms) == 1:
                count = f'min(size{src}, max(0, {count}))'
            lines.append(f'    split{i} = {count}')
            low, high = f'max(0, split{i}-1)', f'min(size{src}-1, split{i})'
        answer = f'{kind}({at(low, "left")}, {at(high, "right")})'
    lines.append(f'    v{i} = {answer}')


def _map_cost(expr):
    return 4 + 12 * expr.count('*') + 8 * (expr.count('+') + expr.count('-'))


def _scan_maps(graph, poly):
    """Choose arithmetic for retained values of a single range sum."""
    if poly == X:
        return ()
    original = []
    cursor = graph.values[graph.result].inputs[0]
    while graph.values[cursor].kind != 'range':
        node = graph.values[cursor]
        if node.kind == 'map':
            original.append(node.stage.polynomial.text)
        cursor = node.inputs[0]
    # Expanding a chain of squares can introduce more multiplications.
    fused = horner(poly, 'x')
    if _map_cost(fused) < sum(map(_map_cost, original)):
        return (fused,)
    return tuple(reversed(original))


@dataclass(frozen=True)
class _ScanCost:
    formula: int
    per_item: int

    @property
    def limit(self):
        return min(128, self.formula // self.per_item)


def _scan_cost(graph, terms, poly, maps):
    """Estimated rank-search cost divided by work per scanned item."""
    # Charge the scan for the operations it will actually emit.
    degree = len(poly) - 1
    search = 1000 + (1200 + 80 * (degree - 1)) * len(terms)
    per_item = 30 + sum(map(_map_cost, maps))
    for i in graph.live():
        node = graph.values[i]
        if node.kind in ('clip', 'residue', 'exclude'):
            per_item += 20
        elif node.kind in ('skip', 'take'):
            per_item += 10
    return _ScanCost(search, per_item)


def _guaranteed_matches(source, terms, budget):
    """Lower bound for any prefix of exactly budget source items."""
    matches = 0
    for seq, weight in terms.items():
        # A clipped progression need not cover the start of the range.
        if seq.lo != MIN_BOUND or seq.hi != MAX_BOUND:
            return 0
        common = gcd(abs(source.stride), seq.step)
        period = seq.step // common
        # A compatible residue occurs once per period. A non-coprime
        # stride may never hit it, so only subtract its worst case.
        if weight < 0:
            matches += weight * ((budget + period - 1) // period)
        elif common == 1:
            matches += weight * (budget // period)
    return max(0, matches)


def _short_paths(graph, totals, progressions, windows):
    """Ordered shortcuts for a single reduction with input-dependent length."""
    result = graph.values[graph.result]
    if result.kind not in ('sum', 'count') or graph.result not in totals:
        return
    src, poly = totals[graph.result]
    terms = progressions[src]
    if not terms:
        return
    base = next(iter(terms)).base
    source = graph.values[base]
    start, stop = source.bounds
    if start.dynamic == stop.dynamic:
        return
    if (result.inputs[0] == base and result.kind == 'sum'
            and not start.dynamic and abs(source.stride) > 1):
        yield source, 4, 'prefix table', None
    elif src in windows:
        _, skip, stop = windows[src]
        # Filters can only remove items. Even a large skip needs no scan.
        if skip:
            yield source, skip, 'zero', None
        # Constant sums and counts already use the cheap length formula.
        if len(poly) > 1 and len(terms) > 1:
            maps = _scan_maps(graph, poly)
            budget = _scan_cost(graph, terms, poly, maps).limit
            if skip < budget:
                # The reference loop checks exhaustion on the next iteration.
                if stop is not None and stop <= _guaranteed_matches(source, terms, budget - 1):
                    yield source, budget, 'bounded staged', maps
                else:
                    yield source, budget, 'staged', maps


def _length_test(source, limit):
    # Fold direction and offsets into one comparison for variable lengths.
    start, stop = source.bounds
    lo, hi = (start, stop) if source.stride > 0 else (stop, start)
    cutoff = limit * abs(source.stride) + lo.offset - hi.offset
    return f'data <= {cutoff}' if hi.dynamic else f'data >= {-cutoff}'


@dataclass(frozen=True)
class _Fusion:
    ops: dict
    cost: _ScanCost
    test: str | None
    branches: dict | None = None


def _branch_plan(graph, ops, progressions, windows):
    branches = {src: windows.get(src, (src, 0, None)) for src, _ in ops.values()}
    if any(not progressions[src] for src in branches):
        return None
    bases = {next(iter(progressions[src])).base for src in branches}
    if len(bases) != 1:
        return None
    source = graph.values[next(iter(bases))]
    # Keep the formula path for large inputs unless every branch has
    # a proven stopping point. Price each distinct map within its branch.
    transforms = {(src, poly) for i, (src, poly) in ops.items()
                  if graph.values[i].kind != 'count' and poly != X}
    work = 40 + 30 * len(branches) + 15 * len(ops)
    work += sum(_map_cost(horner(poly, 'x')) for _, poly in transforms)
    work += 20 * sum(graph.values[i].kind in ('clip', 'residue', 'exclude')
                     for i in graph.live())
    # Unsliced sources avoid the two rank lookups for slice boundaries.
    search = sum((1200 if src in windows else 800) * len(progressions[src])
                 if len(progressions[src]) > 1 else 400 for src in branches)
    estimate = _ScanCost(search, work)
    limit = estimate.limit
    if not limit:
        return None
    if all(stop is not None and stop <= _guaranteed_matches(source, progressions[src], limit)
           for src, (_, _, stop) in branches.items()):
        return _Fusion(ops, estimate, None, branches)
    start, end = source.bounds
    if start.dynamic == end.dynamic:
        if len(range(start.offset, end.offset, source.stride)) <= limit:
            return _Fusion(ops, estimate, None, branches)
        return None
    return _Fusion(ops, estimate, _length_test(source, limit), branches)


def _fusion_plan(graph, arrays, progressions, windows):
    """Price a single loop for reductions on the same filtered sequence."""
    if not arrays:
        return None
    live = graph.live()
    ops = {i: arrays[node.inputs[0]] for i, node in enumerate(graph.values)
           if i in live and node.kind in ('sum', 'count', 'min', 'max', 'nth')}
    if len(ops) < 2:
        return None
    if len({src for src, _ in ops.values()}) > 1:
        return _branch_plan(graph, ops, progressions, windows)
    src = next(iter(ops.values()))[0]
    terms = progressions[src]
    # Direct indexing and arithmetic sums usually beat a scan on their own.
    if len(terms) < 2 or not any(graph.values[i].kind in ('min', 'max', 'nth') for i in ops):
        return None
    source = graph.values[next(iter(terms)).base]
    _, skip, stop = windows.get(src, (src, 0, None))
    maps = {poly for i, (_, poly) in ops.items()
            if graph.values[i].kind != 'count' and poly != X}
    cost = 40 + 15 * len(ops) + sum(_map_cost(horner(p, 'x')) for p in maps)
    cost += 20 * sum(graph.values[i].kind in ('clip', 'residue', 'exclude') for i in live)
    estimate = _ScanCost(1000 + 1200 * len(terms), cost)
    limit = estimate.limit
    if not limit:
        return None
    if stop is not None and stop <= _guaranteed_matches(source, terms, limit - 1):
        return _Fusion(ops, estimate, None)
    start, end = source.bounds
    if start.dynamic == end.dynamic:
        if len(range(start.offset, end.offset, source.stride)) <= limit:
            return _Fusion(ops, estimate, None)
        return None
    if skip >= limit:
        return None
    return _Fusion(ops, estimate, _length_test(source, limit))


def _emit_fused_loop(lines, graph, ops, cursor, steps, limits):
    """Use one position counter and one evaluation per distinct polynomial."""
    stride = graph.values[cursor].stride
    lines.append('    seen = 0')
    for i in ops:
        if graph.values[i].kind == 'sum':
            lines.append(f'    v{i} = 0')
    lines.append(f'    for x in range(lo{cursor}, hi{cursor}, {stride}):')
    if limits:
        lines.append('        if ' + ' or '.join(f'{c} == 0' for c in limits) + ': break')
    lines.extend(reversed(steps))
    checks = _emit_updates(lines, graph, ops, 'seen', '        ')
    lines.append('        seen += 1')
    lines.extend(checks.values())


def _emit_updates(lines, graph, ops, seen, pad):
    """Emit one group's updates and return its post-loop checks by IR index."""
    values = {X: 'x'}
    checks = {}
    checked = -1
    for i, (_, poly) in ops.items():
        node = graph.values[i]
        kind = node.kind
        if kind == 'count':
            checks[i] = f'    v{i} = {seen}'
            continue
        if poly not in values:
            values[poly] = f'mapped{i}'
            lines.append(f'{pad}mapped{i} = {horner(poly, "x")}')
        value = values[poly]
        if kind == 'sum':
            lines.append(f'{pad}v{i} += {value}')
            continue
        if kind == 'nth':
            index = node.count
            lines.append(f'{pad}if {seen} == {index}: v{i} = {value}')
            reason = f'nth({index}) out of range'
        else:
            index = 0
            op = '<' if kind == 'min' else '>'
            lines.append(f'{pad}if not {seen} or {value} {op} v{i}: v{i} = {value}')
            reason = f'{kind}() on empty range'
        # Check in source order, after the loop has established the length.
        if index > checked:
            checks[i] = f"    if {seen} <= {index}: raise ValueError('{reason}')"
            checked = index
    return checks


def _emit_branches(lines, graph, fusion):
    """Share filter nodes and count matches before applying each slice."""
    groups = {}
    for i, (src, poly) in fusion.ops.items():
        groups.setdefault(src, {})[i] = src, poly
        if graph.values[i].kind == 'sum':
            lines.append(f'    v{i} = 0')
    filters = set()
    roots = {}
    for src, (root, _, _) in fusion.branches.items():
        roots.setdefault(root, []).append(src)
        cursor = root
        while graph.values[cursor].kind != 'range':
            filters.add(cursor)
            cursor = graph.values[cursor].inputs[0]
        lines.append(f'    seen{src} = 0')
    base = cursor  # All paths end at the same range, checked by _branch_plan.
    for root, sources in roots.items():
        if sources != [root]:
            lines.append(f'    pos{root} = 0')
    lines.append(f'    for x in range(lo{base}, hi{base}, {graph.values[base].stride}):')
    for i in sorted(filters):
        node = graph.values[i]
        parent = node.inputs[0]
        prefix = '' if parent == base else f'match{parent} and '
        if node.kind == 'clip':
            predicate = f'x {node.stage.op} {node.stage.value}'
        else:
            op = '!=' if node.kind == 'exclude' else '=='
            predicate = f'x % {node.count} {op} {node.integer}'
        lines.append(f'        match{i} = {prefix}{predicate}')

    checks = {}
    done = []
    for root, sources in roots.items():
        pad = '        '
        if root != base:
            lines.append(f'        if match{root}:')
            pad += '    '
        for src in sources:
            _, start, stop = fusion.branches[src]
            if src == root:
                checks.update(_emit_updates(lines, graph, groups[src], f'seen{src}', pad))
                lines.append(f'{pad}seen{src} += 1')
                continue
            guard = f'{start} <= pos{root}'
            if stop is not None:
                guard += f' < {stop}'
                done.append(f'pos{root} >= {stop}')
            lines.append(f'{pad}if {guard}:')
            checks.update(_emit_updates(lines, graph, groups[src], f'seen{src}', pad + '    '))
            lines.append(f'{pad}    seen{src} += 1')
        if sources != [root]:
            lines.append(f'{pad}pos{root} += 1')
    if len(done) == len(groups):
        lines.append('        if ' + ' and '.join(done) + ': break')
    # Groups can interleave in the source. The earliest failing operation wins.
    lines.extend(checks[i] for i in sorted(checks))


def _emit_short_paths(lines, graph, paths):
    for source, limit, action, maps in paths:
        if action == 'bounded staged':
            lines.extend(_range_body(graph, False, scan_maps=maps))
            return True
        start, stop = source.bounds
        lines.append(f'    if {_length_test(source, limit)}:')
        if action == 'zero':
            lines.append('        return 0')
        elif action == 'prefix table':
            step = source.stride
            sums = tuple(k * (2*start.offset + (k-1)*step) // 2 for k in range(1, limit+1))
            end = stop.render('data')
            span = f'{end} - {start.offset}' if step > 0 else f'{start.offset} - {end}'
            lines.append(f'        span = {span}')
            lines.append(f'        return 0 if span <= 0 else {sums}[(span - 1) // {abs(step)}]')
        else:
            lines.extend('    ' + line for line in _range_body(graph, False, scan_maps=maps))
    return False


def lower_range(graph, mode):
    closed = graph.strategy(mode) in ('closed-form', 'exact', 'range-extrema', 'range-index')
    return '\n'.join(['def main(data):', *_range_body(graph, closed)])


def _range_body(graph, closed, *, scan_maps=None, fused=None):
    trees = {}
    if closed:
        graph, trees, _ = scalar_lowering(graph)
    if closed and graph.unbounded:
        affine = exact_affine(graph)
        if affine is not None:
            return ['    return ' + horner(affine, 'data')]
    live = graph.live()
    arrays, totals, progressions = _analyze(graph) if closed else ({}, {}, {})
    selections = _selections(graph, arrays) if closed else {}
    windows = _windows(graph, arrays)
    summed_sources = {src for src, _ in totals.values() if progressions[src]}
    summed_sources.update(src for src, _ in selections.values() if progressions[src])
    summed_sources.update(windows[i][0] for i in tuple(summed_sources) if i in windows)
    need_end = {src for src, poly in totals.values() if len(poly) > 1}
    selected = {src for src, _ in selections.values() if progressions[src]}
    # Build at most one rank lookup per unsliced source. Count-only windows
    # need its size but no search functions.
    slices = summed_sources & windows.keys()
    roots = (selected - windows.keys()) | {windows[i][0] for i in slices}
    sized = roots | selected | (slices - need_end)
    # A constant map still needs the bounds check, but never the element.
    indexed = {src for src, poly in selections.values() if len(poly) > 1 and progressions[src]}
    lookups = (indexed - windows.keys()) | {
        windows[i][0] for i in slices if i in indexed or i in need_end}
    ranks, points, checked = {}, {}, {}
    bases = {seq.base for src in summed_sources for seq in progressions[src]}
    lines = []
    fusion = _fusion_plan(graph, arrays, progressions, windows)
    if fusion:
        body = _range_body(graph, False, fused=fusion)
        if fusion.test is None:
            return body
        lines.append(f'    if {fusion.test}:')
        lines.extend('    ' + line for line in body)
    if closed and _emit_short_paths(lines, graph, _short_paths(graph, totals, progressions, windows)):
        return lines
    cached = {}
    indices = {}

    def term(idx):
        if idx < graph.arity:
            return 'data' if graph.arity == 1 else f'data[{idx}]'
        if not closed or idx not in totals:
            return f'v{idx}'
        src, poly = totals[idx]
        if len(poly) == 1 and src in sized:
            return f'size{src}' if poly[0] == 1 else f'({poly[0]} * size{src})'
        parts = []
        for j, (seq, weight) in enumerate(progressions[src].items()):
            label, period = indices[src, j]
            mapped = poly
            if len(poly) > 1 and (seq.step != 1 or seq.residue):
                mapped = compose(poly, (seq.residue, seq.step))
            value = series(label, mapped, graph.values[src], period)
            parts.append(value if weight == 1 else f'({weight} * {value})')
        if not parts:
            return '0'
        return parts[0] if len(parts) == 1 else '(' + ' + '.join(parts) + ')'

    def series(src, poly, source, period):
        if (src, poly) in cached:
            return cached[src, poly]
        if len(poly) == 1:
            return f'n{src}' if poly[0] == 1 else f'({poly[0]} * n{src})'
        if len(poly) == 2:
            # Preserve the compact arithmetic-series path for affine maps.
            key = (src, X)
            if key not in cached:
                lines.append(f'    s{src} = n{src} * (lo{src} + hi{src} - {period}) // 2')
                cached[key] = f's{src}'
            b, a = poly
            if not b:
                return f's{src}' if a == 1 else f'({a} * s{src})'
            return f'({a} * s{src} + {b} * n{src})'
        q, d = antidifference(poly, period)
        if source.kind != 'range' or source.stride != 1:
            # Clipped or rounded bounds are not polynomials in the input.
            expr = f'({horner(q, f"hi{src}")} - {horner(q, f"lo{src}")})'
        else:
            numerator = shifted_sum(q, source.bounds)
            expr = horner(numerator, 'data')
        name = f'poly{len(cached)}'
        lines.append(f'    {name} = {expr} // {d} if n{src} else 0')
        cached[src, poly] = name
        return name

    for i, node in enumerate(graph.values):
        if i < graph.arity or i not in live:
            continue
        if node.kind == 'literal':
            lines.append(f'    v{i} = {node.integer}')
        elif node.kind == 'range' and (not closed or i in bases):
            lo, hi = (b.render('data') for b in node.bounds)
            if closed and node.stride < 0:
                # The descending interval (stop, start] becomes [stop+1, start+1).
                lo, hi = f'({hi} + 1)', f'({lo} + 1)'
            lines.extend([f'    lo{i} = {lo}', f'    hi{i} = {hi}'])
        elif i in selections:
            src, poly = selections[i]
            _emit_selection(lines, graph, i, src, poly, progressions[src],
                            ranks, windows, points, checked)
        elif node.kind in ('sum', 'count', 'min', 'max', 'nth') and not closed:
            if fused and i != next(iter(fused.ops)):
                continue
            if fused and fused.branches:
                _emit_branches(lines, graph, fused)
                continue
            # Explicit staged mode retains the original arithmetic and order.
            cursor = node.inputs[0]
            steps = []
            limits = []
            while graph.values[cursor].kind != 'range':
                step = graph.values[cursor]
                if step.kind in ('residue', 'exclude'):
                    skip = '==' if step.kind == 'exclude' else '!='
                    steps.append(f'        if x % {step.count} {skip} {step.integer}: continue')
                elif step.kind in ('skip', 'take'):
                    counter = f'remaining{cursor}'
                    lines.append(f'    {counter} = {step.count}')
                    if step.kind == 'skip':
                        steps.append(f'        if {counter}: {counter} -= 1; continue')
                    else:
                        limits.append(counter)
                        steps.append(f'        {counter} -= 1')
                elif step.kind == 'clip':
                    steps.append(f'        if not (x {step.stage.op} {step.stage.value}): continue')
                elif scan_maps is None and not fused:
                    steps.append('        x = ' + step.stage.polynomial.text)
                cursor = step.inputs[0]
            if fused:
                _emit_fused_loop(lines, graph, fused.ops, cursor, steps, limits)
                continue
            stride = graph.values[cursor].stride
            extreme = node.kind in ('min', 'max')
            initial = 'None' if extreme else str(node.count) if node.kind == 'nth' else '0'
            lines.extend([f'    v{i} = {initial}', f'    for x in range(lo{cursor}, hi{cursor}, {stride}):'])
            if limits:
                exhausted = ' or '.join(f'{counter} == 0' for counter in limits)
                action = f"raise ValueError('nth({node.count}) out of range')" if node.kind == 'nth' else 'break'
                lines.append(f'        if {exhausted}: {action}')
            lines.extend(reversed(steps))
            if scan_maps is not None:
                # Filters precede maps. Pure integer maps commute with slices,
                # so only evaluate them for items that enter the sum.
                for expr in scan_maps[:-1]:
                    lines.append('        x = ' + expr)
                increment = scan_maps[-1] if scan_maps else 'x'
                lines.append(f'        v{i} += {increment}')
            elif node.kind == 'nth':
                lines.extend([f'        if v{i} == 0:', f'            v{i} = x',
                              '            break', f'        v{i} -= 1', '    else:',
                              f"        raise ValueError('nth({node.count}) out of range')"])
            elif extreme:
                lines.append(f'        v{i} = x if v{i} is None else {node.kind}(v{i}, x)')
                lines.append(f"    if v{i} is None: raise ValueError('{node.kind}() on empty range')")
            else:
                increment = '1' if node.kind == 'count' else 'x'
                lines.append(f'        v{i} += {increment}')
        elif node.kind == 'if':
            lines.append(f'    v{i} = {render(node, term, closed, tree=trees.get(i))}')
        elif node.kind in ('+', '-', '*') and not (closed and i in totals):
            left, right = node.inputs
            lines.append(f'    v{i} = {term(left)} {node.kind} {term(right)}')
        if i in summed_sources and i in windows:
            _emit_window(lines, graph, i, windows[i], progressions[i], indices, points,
                         selected=i in selected, summed=i in need_end)
        elif i in summed_sources:
            for j, seq in enumerate(progressions[i]):
                if node.kind == 'range' and node.stride == 1:
                    lines.append(f'    n{i} = max(0, hi{i} - lo{i})')
                    indices[i, j] = str(i), 1
                else:
                    label = f'{i}_{j}'
                    period = _emit_indices(lines, label, seq, graph.values[seq.base], i in need_end)
                    indices[i, j] = label, period
            if i in roots:
                ranks[i] = _emit_ranks(lines, graph, i, progressions[i], indices,
                                       size_only=i not in lookups)
    lines.append(f'    return {term(graph.result)}')
    return lines


def benchmark(graph, compile_fn):
    from statistics import median
    from timeit import repeat

    fast = compile_fn(graph, 'auto')
    reference = compile_fn(graph, 'staged')
    bounds = [(node.bounds, node.stride) for i, node in enumerate(graph.values)
              if node.kind == 'range' and i in graph.live()]
    column = {'range-extrema': 'extrema_us', 'range-index': 'index_us'}
    print('input,staged_us,' + column.get(graph.strategy('auto'), 'closed_form_us'))
    for n in (10, 1000, 100000, 1000000):
        # Avoid surprise billion-element loops for custom endpoints.
        work = 0
        for pair, stride in bounds:
            lo, hi = (int(b.dynamic) * n + b.offset for b in pair)
            work += len(range(lo, hi, stride))
        if work > 2000000:
            print(f'{n},skipped,skipped')
            continue
        try:
            result = fast(n)
        except ValueError as error:
            missing = str(error).startswith('nth(') and str(error).endswith(' out of range')
            if not missing and str(error) not in ('min() on empty range', 'max() on empty range'):
                raise
            try:
                reference(n)
            except ValueError as other:
                if str(error) == str(other):
                    status = 'out_of_range' if missing else 'empty'
                    print(f'{n},{status},{status}')
                    continue
            raise RuntimeError('range aggregation mismatch') from error
        if result != reference(n):
            raise RuntimeError('range aggregation mismatch')
        times = []
        for fn, loops in [(reference, max(1, 10000 // max(1, work))), (fast, 10000)]:
            elapsed = median(repeat(lambda: fn(n), number=loops, repeat=5))
            times.append(f'{elapsed * 1e6 / loops:.4f}')
        print(n, *times, sep=',')
