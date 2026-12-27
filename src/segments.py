"""Combine linear combinations of array sums by input interval."""
from collections import defaultdict
from typing import NamedTuple

from src.aggregate import AffineSum
from src.bounds import Count, MAX
from src.conditions import restrict
from src.frontend import Graph, Reduction, Stage
from src.identities import Expansion, TooLarge
from src.polynomial import MAX_BITS
from src.pushdown import INPUT, inverse

LOW, HIGH, _ = INPUT
MAX_PARTS = 12


class Part(NamedTuple):
    lo: int
    hi: int
    a: int
    b: int

    def tests(self):
        if self.lo == self.hi:
            return (Stage('filter', '==', self.lo),)
        tests = []
        if self.lo > LOW:
            tests.append(Stage('filter', '>=', self.lo))
        if self.hi < HIGH:
            tests.append(Stage('filter', '<=', self.hi))
        return tuple(tests)

    def condition(self):
        return ' and '.join(f'x {s.op} {s.value}' for s in self.tests())

    def aggregate(self):
        if self.lo == self.hi:
            return Count(self.a*self.lo + self.b, self.tests())
        if not self.a:
            return Count(self.b, self.tests())
        return AffineSum(self.tests(), self.a, self.b, max(abs(self.lo), abs(self.hi)))


class Length(NamedTuple):
    coefficients: tuple[int, ...]  # ascending degree, signed i64 literals


class Combined(NamedTuple):
    bias: int
    parts: tuple[Part, ...]
    powers: tuple[tuple[int, int], ...] = ()

    def remainder(self):
        terms = [f'{c} * len(data) ** {degree}' for degree, c in self.powers]
        if self.bias:
            terms.append(str(self.bias))
        return ' + '.join(terms)

    def reduction(self):
        """Return an equivalent single reduction for the native backend, if possible."""
        if self.powers or self.bias:
            if len(self.parts) > 1 or any(p.tests() or p.a for p in self.parts):
                return None
            coefficients = [self.bias, self.parts[0].b if self.parts else 0]
            for degree, c in self.powers:
                coefficients.extend([0] * (degree + 1 - len(coefficients)))
                coefficients[degree] = c
            while len(coefficients) > 1 and not coefficients[-1]:
                coefficients.pop()
            if all(abs(c) <= MAX for c in coefficients):
                return Length(tuple(coefficients))
            return None
        if len(self.parts) > 1:
            return None
        if not self.parts:
            return Reduction((Stage('map', '*', 0),))
        part, = self.parts
        if not all(LOW <= k <= HIGH for k in (part.a, part.b)):
            return None
        stages = list(part.tests())
        if part.a != 1:
            stages.append(Stage('map', '*', part.a))
        if part.b:
            stages.append(Stage('map', '+', part.b))
        return Reduction(tuple(stages))

    def explain(self):
        yield f'combined sum: intervals={len(self.parts)}, constant={self.bias}'
        extra = self.remainder()
        if not self.parts:
            yield '  result: ' + (extra or '0')
        elif len(self.parts) == 1 and not self.parts[0].tests():
            term = self.parts[0].aggregate()
            expr = term.expression() if isinstance(term, Count) else term.formula('sum(data)', 'len(data)')
            yield '  result: ' + expr + (f' + {extra}' if extra else '')
        elif self.powers:
            yield '  add after aggregation: ' + extra
        for part in self.parts:
            yield f'  [{part.lo}, {part.hi}]: {part.a} * x + {part.b}'

    def python(self):
        extra = self.remainder()
        suffix = f' + {extra}' if extra else ''
        if not self.parts:
            body = '    return ' + (extra or '0')
        elif len(self.parts) == 1:
            term = self.parts[0].aggregate()
            if isinstance(term, Count):
                body = '    return ' + term.expression(python=True)
            else:
                body = term.python()
            body += suffix
        else:
            init, cases, result = [], [], []
            for i, part in enumerate(self.parts):
                term = part.aggregate()
                total, size = f's{i}', f'n{i}'
                tests = part.condition()
                if isinstance(term, Count):
                    a, b = 0, term.weight
                else:
                    a, b = term.scale, term.offset
                cases.append(('elif' if i else 'if') + ' ' + tests + ':')
                for name, value, coefficient in [(total, 'x', a), (size, '1', b)]:
                    if coefficient:
                        init.append(f'{name} = 0')
                        cases.append(f'    {name} += {value}')
                        result.append(name if coefficient == 1 else f'{name} * {coefficient}')
            lines = init + ['for x in data:'] + ['    ' + s for s in cases]
            lines.append('return ' + ' + '.join(result) + suffix)
            body = '\n'.join('    ' + line for line in lines)
        return 'def main(data):\n' + body


def intervals(domain):
    if domain is None:
        return
    start, hi, holes = domain
    for x in sorted(k for k in holes if start <= k <= hi):
        if start < x:
            yield start, x-1
        start = x+1
    if start <= hi:
        yield start, hi


def partition(events):
    """Sweep a closed integer domain using deltas at lo and hi+1."""
    parts = []
    a = b = 0
    points = sorted(events)
    for lo, end in zip(points, points[1:]):
        da, db = events[lo]
        a, b = a+da, b+db
        hi = end-1
        if (not a and not b) or (lo == hi and a*lo+b == 0):
            continue
        if parts and parts[-1][2:] == (a, b):
            prev = parts[-1]
            # A single missing input may be the root of the same affine expression.
            if prev.hi+1 == lo or (prev.hi+2 == lo and a*(lo-1)+b == 0):
                lo = parts.pop().lo
        parts.append(Part(lo, hi, a, b))
    return tuple(parts)


def combine_sums(graph):
    if not isinstance(graph, Graph) or graph.values[0].dtype != '[i32]':
        return None
    live = graph.live()
    if len(live) > 1024 or graph.values[graph.result].dtype != 'int':
        return None
    # Array states describe the value a*x+b and the set of surviving original x.
    arrays = {0: (1, 0, INPUT)}
    constants = {}
    nonlinear = False
    for i, node in enumerate(graph.values):
        if not i or i not in live:
            continue
        if node.kind in ('map', 'filter'):
            a, b, domain = arrays[node.inputs[0]]
            op, k = node.stage.op, node.stage.value
            if node.kind == 'filter':
                test = inverse(a, b, op, k)
                if domain and test:
                    domain = restrict(domain, test.op, test.value)
            elif op == '*':
                a, b = a*k, b*k
            else:
                b += k if op == '+' else -k
            if max(a.bit_length(), b.bit_length()) > MAX_BITS:
                return None
            arrays[i] = a, b, domain
        elif node.kind == 'literal':
            constants[i] = node.integer
        elif node.kind in ('+', '-', '*'):
            left, right = node.inputs
            if left in constants and right in constants:
                x, y = constants[left], constants[right]
                value = x*y if node.kind == '*' else x+y if node.kind == '+' else x-y
                if value.bit_length() > MAX_BITS:
                    return None
                constants[i] = value
            elif node.kind == '*' and left not in constants and right not in constants:
                nonlinear = True
        elif node.kind != 'sum':
            return None

    if nonlinear:
        try:
            return simplify_products(graph, live, arrays)
        except TooLarge:
            return None

    # Visit each shared scalar once after accumulating all its use coefficients.
    weights = defaultdict(int, {graph.result: 1})
    events = defaultdict(lambda: [0, 0])
    bias = 0
    for i in sorted(live, reverse=True):
        w = weights[i]
        if not w:
            continue
        if w.bit_length() > MAX_BITS:
            return None
        node = graph.values[i]
        if i in constants:
            bias += w*constants[i]
        elif node.kind == 'sum':
            a, b, domain = arrays[node.inputs[0]]
            for lo, hi in intervals(domain):
                for point, delta in ((lo, w), (hi+1, -w)):
                    events[point][0] += delta*a
                    events[point][1] += delta*b
                if len(events) > 512:
                    return None
        else:
            left, right = node.inputs
            if node.kind == '*':
                if right in constants:
                    left, right = right, left
                weights[right] += w*constants[left]
            else:
                weights[left] += w
                weights[right] += w if node.kind == '+' else -w
    return finish(events, bias)


def finish(events, bias, powers=()):
    parts = partition(events)
    if len(parts) > MAX_PARTS or bias.bit_length() > MAX_BITS:
        return None
    if any(max(p.a.bit_length(), p.b.bit_length()) > MAX_BITS for p in parts):
        return None
    return Combined(bias, parts, powers)


def simplify_products(graph, live, arrays):
    """Keep a rewrite only if all remaining products depend on length alone."""
    expansion = Expansion()
    forms = {}
    for i in sorted(live):
        node = graph.values[i]
        if node.kind == 'literal':
            forms[i] = {(): node.integer} if node.integer else {}
        elif node.kind == 'sum':
            a, b, domain = arrays[node.inputs[0]]
            terms = {}
            for lo, hi in intervals(domain):
                expansion.interval(terms, lo, hi, a, b)
            forms[i] = terms
        elif node.kind in ('+', '-', '*'):
            left, right = node.inputs
            forms[i] = expansion.combine(forms[left], node.kind, forms[right])

    # Convert linear prefixes back to ordinary interval deltas. The full
    # domain's count is len(data), so powers of it require no input scan.
    events = defaultdict(lambda: [0, 0])
    powers = []
    result = forms[graph.result]
    for key, coefficient in result.items():
        if len(key) == 1:
            point, statistic = key[0]
            events[LOW][statistic] += coefficient
            events[point + 1][statistic] -= coefficient
        elif key:
            if any(atom != (HIGH, 1) for atom in key):
                return None
            powers.append((len(key), coefficient))
    return finish(events, result.get((), 0), tuple(sorted(powers)))
