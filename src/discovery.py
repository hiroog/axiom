"""Infer piecewise formulas from exact examples, then independently check them."""
from dataclasses import dataclass
from fractions import Fraction
from math import lcm

from src.conditions import polynomial_at, tests
from src.generalize import MAX_TERMS, Proposal, evaluate, pair_limit, trials
from src.polynomial import antidifference, display, horner
from src.ranges import analyze, shifted_sum

MIN_INPUT, STOP = -(2**31), 2**31
MAX_DEGREE = 32
MAX_PIECES = 32
MAX_BITS = 8192


class BudgetExceeded(Exception):
    """Use the ordinary range backend when discovery would be too expensive."""


def trim(coeffs):
    while len(coeffs) > 1 and not coeffs[-1]:
        coeffs.pop()
    if len(coeffs) > MAX_DEGREE + 1:
        raise BudgetExceeded('degree exceeds 32')
    if any(max(c.numerator.bit_length(), c.denominator.bit_length()) > MAX_BITS
           for c in coeffs):
        raise BudgetExceeded('coefficient budget exceeded')
    return tuple(coeffs)


def arithmetic(a, op, b):
    if op == '*':
        if len(a) + len(b) - 2 > MAX_DEGREE:
            raise BudgetExceeded('product degree exceeds 32')
        out = [Fraction(0)] * (len(a) + len(b) - 1)
        for i, x in enumerate(a):
            for j, y in enumerate(b):
                out[i+j] += x*y
    else:
        out = list(a) + [Fraction(0)] * max(0, len(b) - len(a))
        for j, y in enumerate(b):
            out[j] += y if op == '+' else -y
    return trim(out)


def infer(start, values):
    """Newton forward differences, given only consecutive integer observations."""
    if not values:
        raise ValueError('need at least one observation')
    row = list(values)
    result = (Fraction(0),)
    basis = (Fraction(1),)
    order = 0
    while row:
        result = arithmetic(result, '+', tuple(c*row[0] for c in basis))
        row = [y-x for x, y in zip(row, row[1:])]
        if not any(row):
            break
        basis = arithmetic(basis, '*', (Fraction(-start-order), Fraction(1)))
        order += 1
        basis = tuple(c/order for c in basis)
    return result


def verify(candidate, reference, lo, stop):
    """Coefficient identity, or exhaustive equality on a finite short interval."""
    if candidate == reference:
        return True, 'identity'
    # A nonzero degree-d difference has at most d distinct roots.
    for x in range(lo, min(stop, lo + max(len(candidate), len(reference)))):
        if evaluate(candidate, x) != evaluate(reference, x):
            return False, x
    return True, 'exhaustive'


def match(rules, reference, lo, stop):
    # A degree-d polynomial is unique on d+1 points. Shorter domains
    # can also use a lower-degree rule, after checking every input.
    width = stop - lo
    for candidate in rules:
        if len(candidate) > width:
            continue
        if len(reference) <= width and candidate != reference:
            continue
        ok, proof = verify(candidate, reference, lo, stop)
        if ok:
            return candidate, proof
    return None


def intervals(graph, live):
    cuts = {MIN_INPUT, STOP}
    for i in live:
        node = graph.values[i]
        if node.kind == 'if':
            for idx, op, k in tests(node.condition):
                if isinstance(k, tuple) or node.inputs[idx] != 0:
                    raise BudgetExceeded('conditional on a computed value')
                if op in ('<', '>=', '==', '!='):
                    cuts.add(k)
                if op in ('>', '<=', '==', '!='):
                    cuts.add(k+1)
        if node.kind != 'range':
            continue
        lo, hi = node.bounds
        if lo.dynamic == hi.dynamic:
            continue
        # Nonempty exactly when hi > lo.
        cut = lo.offset-hi.offset+1 if hi.dynamic else hi.offset-lo.offset
        if MIN_INPUT < cut < STOP:
            cuts.add(cut)
    if len(cuts)-1 > MAX_PIECES:
        raise BudgetExceeded('more than 32 intervals')
    ordered = sorted(cuts)
    return list(zip(ordered, ordered[1:]))


def identity_for(graph, sums, at):
    """Build the reference polynomial from IR, without the sample values."""
    values = {0: (Fraction(0), Fraction(1))}
    live = graph.live()
    for i, node in enumerate(graph.values):
        if i not in live:
            continue
        if node.kind == 'literal':
            values[i] = (Fraction(node.integer),)
        elif i in sums:
            (lo, hi), poly = sums[i]
            nonempty = hi.dynamic*at + hi.offset > lo.dynamic*at + lo.offset
            values[i] = poly if nonempty else (Fraction(0),)
        elif node.kind == 'if':
            values[i] = polynomial_at(node, at, values, arithmetic)
        elif node.kind in ('+', '-', '*') and node.inputs[0] in values and node.inputs[1] in values:
            left, right = node.inputs
            values[i] = arithmetic(values[left], node.kind, values[right])
    return values[graph.result]


@dataclass(frozen=True)
class Piece:
    lo: int
    stop: int
    start: int
    samples: tuple
    coeffs: tuple
    proof: str
    counterexample: tuple | None
    proposal: Proposal | None = None
    attempts: int = 0
    limit: int = 0

    def formula(self, name, render):
        return format_poly(self.coeffs, name, render)


def format_poly(coeffs, name, render):
    d = lcm(*(c.denominator for c in coeffs))
    nums = tuple(int(c*d) for c in coeffs)
    expr = render(nums, name)
    return expr if d == 1 else f'({expr}) // {d}'


@dataclass(frozen=True)
class Discovery:
    pieces: tuple
    fallback: str = ''

    def report(self):
        if self.fallback:
            return 'fallback: ' + self.fallback
        lines = []
        for p in self.pieces:
            origin = (f'samples from {p.start}: {list(p.samples)}'
                      if p.samples else 'reused rule (0 samples)')
            lines.append(f'[{p.lo}, {p.stop}) {origin}')
            if p.attempts:
                lines.append(f'  pair search: {p.attempts} tried, limit {p.limit}')
            if p.proposal:
                u, v = p.proposal.weights
                lines.append(f'  generalized: ({u}) * A + ({v}) * B')
                for label, poly in zip('AB', p.proposal.sources):
                    lines.append(f'    {label} = {format_poly(poly, "n", display)}')
            if p.counterexample is not None:
                x, guessed, actual = p.counterexample
                lines.append(f'  rejected first candidate at input {x}: {guessed} != {actual}')
            lines.append(f'  verified ({p.proof}): {p.formula("n", display)}')
        return '\n'.join(lines)

    def emit(self):
        if not self.pieces:
            raise ValueError('cannot emit unverified candidate')
        lines = ['def main(data):']
        for i, p in enumerate(self.pieces):
            # Keep proofs per interval, but emit one guard per run of equal formulas.
            if i+1 < len(self.pieces) and self.pieces[i+1].coeffs == p.coeffs:
                continue
            expr = p.formula('data', horner)
            if p.stop == STOP:
                lines.append(f'    return {expr}')
            else:
                lines.append(f'    if data < {p.stop}:')
                lines.append(f'        return {expr}')
        return '\n'.join(lines)


def generalize(rules, start, samples, reference, lo, stop, limit):
    attempts = 0
    for proposal in trials(rules, start, samples, limit):
        attempts += 1
        if proposal is None:
            continue
        ok, proof = verify(proposal.coeffs, reference, lo, stop)
        if ok:
            return Piece(lo, stop, start, samples, proposal.coeffs, proof, None,
                         proposal, attempts, limit), attempts
    return None, attempts


def discover(graph, sample_fn, rules=(), *, history=()):
    if not graph.scalar:
        raise ValueError('discovery requires an i32 range function')
    live = graph.live()
    if any(graph.values[i].kind in ('min', 'max', 'nth', 'skip', 'take') for i in live):
        return Discovery((), 'range selections use the range backend')
    if any(graph.values[i].kind in ('clip', 'residue', 'exclude') or graph.values[i].stride != 1
           for i in live):
        return Discovery((), 'filtered or stepped ranges use the closed-form range backend')
    try:
        if len(graph.values) > 256:
            raise BudgetExceeded('more than 256 IR values')
        _, totals = analyze(graph)
        sums = {}
        for i in live:
            node = graph.values[i]
            if node.kind in ('sum', 'count'):
                src, poly = totals[i]
                bounds = graph.values[src].bounds
                q, d = antidifference(poly)
                sums[i] = (bounds, trim([Fraction(v, d) for v in shifted_sum(q, bounds)]))
        pieces = []
        limit = pair_limit(history)
        for lo, stop in intervals(graph, live):
            reference = identity_for(graph, sums, lo)
            if rules:
                hit = match(rules, reference, lo, stop)
                if hit:
                    candidate, proof = hit
                    pieces.append(Piece(lo, stop, lo, (), candidate, proof, None))
                    continue
            count = min(5, stop-lo)
            start = max(lo, min(1, stop-count))
            samples = ()
            attempts = 0
            if len(rules) >= 2 and stop-lo >= MAX_TERMS:
                samples = (sample_fn(start), sample_fn(start+1))
                hit, attempts = generalize(rules, start, samples, reference, lo, stop, limit)
                if hit:
                    pieces.append(hit)
                    continue
            samples += tuple(sample_fn(start+j) for j in range(len(samples), count))
            candidate = infer(start, samples)
            ok, proof = verify(candidate, reference, lo, stop)
            rejected = None
            if not ok:
                # Prefer the next unseen input when it illustrates the mismatch.
                x = start + count
                if x >= stop or evaluate(candidate, x) == evaluate(reference, x):
                    x = proof
                rejected = (x, evaluate(candidate, x), evaluate(reference, x))
                count = min(len(reference), stop-lo)
                start = max(lo, min(1, stop-count))
                samples = tuple(sample_fn(start+j) for j in range(count))
                candidate = infer(start, samples)
                ok, proof = verify(candidate, reference, lo, stop)
                if not ok:
                    return Discovery((), f'counterexample at input {proof}')
            pieces.append(Piece(lo, stop, start, samples, candidate, proof, rejected,
                                attempts=attempts, limit=limit))
        return Discovery(tuple(pieces))
    except BudgetExceeded as error:
        return Discovery((), str(error))
