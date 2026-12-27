"""Bounded exact expansion of products of prefix sums and prefix counts."""
from src.polynomial import MAX_BITS

MAX_TERMS = 64
MAX_DEGREE = 4
MAX_WORK = 8192


class TooLarge(Exception):
    """The original graph remains executable without this optimization."""


class Expansion:
    # Each monomial is a sorted tuple of (inclusive upper bound, statistic).
    # Statistic 0 denotes the sum and 1 the count. The empty tuple means 1.
    def __init__(self):
        self.remaining = MAX_WORK

    def add(self, dest, key, value):
        self.remaining -= 1
        if self.remaining < 0 or len(key) > MAX_DEGREE:
            raise TooLarge
        coef = dest.get(key, 0) + value
        if not coef:
            dest.pop(key, None)
            return
        if coef.bit_length() > MAX_BITS:
            raise TooLarge
        dest[key] = coef
        if len(dest) > MAX_TERMS:
            raise TooLarge

    def combine(self, left, op, right):
        if op == '*':
            result = {}
            for p, a in left.items():
                for q, b in right.items():
                    self.add(result, tuple(sorted(p + q)), a*b)
            return result
        result = left.copy()
        for key, value in right.items():
            self.add(result, key, value if op == '+' else -value)
        return result

    def interval(self, dest, lo, hi, a, b):
        # sum(a*x+b, lo..hi) = a*(S_hi-S_(lo-1)) + b*(N_hi-N_(lo-1)).
        # Prefixes refer to input values, not positions in the array.
        for point, sign in ((hi, 1), (lo-1, -1)):
            if point >= -2**31:
                self.add(dest, ((point, 0),), sign*a)
                self.add(dest, ((point, 1),), sign*b)
