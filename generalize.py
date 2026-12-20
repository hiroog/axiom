"""Fit a pair of saved polynomials using two consecutive observations."""
from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations, zip_longest

MAX_TERMS = 9
MAX_BASIS = 8


@dataclass(frozen=True)
class Proposal:
    coeffs: tuple
    weights: tuple
    sources: tuple


def evaluate(poly, x):
    result = 0
    for c in reversed(poly):
        result = result*x + c
    return result


def proposals(rules, start, samples):
    # Bound speculative work even for large, externally supplied rule files.
    basis = []
    for poly in reversed(rules):
        if len(poly) > MAX_TERMS or not any(poly):
            continue
        if any(max(c.numerator.bit_length(), c.denominator.bit_length()) > 64
               for c in poly):
            continue
        basis.append((poly, evaluate(poly, start), evaluate(poly, start+1)))
        if len(basis) == MAX_BASIS:
            break

    y, z = samples
    for (p, a, b), (q, c, d) in combinations(basis, 2):
        # Solve u*p + v*q at the two observations, using exact rationals.
        det = a*d - b*c
        if not det:
            continue
        u, v = Fraction(y*d-z*c, det), Fraction(a*z-b*y, det)
        if not u or not v:
            continue
        coeffs = [u*i + v*j for i, j in zip_longest(p, q, fillvalue=0)]
        while len(coeffs) > 1 and not coeffs[-1]:
            coeffs.pop()
        yield Proposal(tuple(coeffs), (u, v), (p, q))
