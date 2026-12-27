"""Exact integer polynomials, coefficients ordered from constant to highest."""
from dataclasses import dataclass
from fractions import Fraction
from math import comb, lcm
import re

X = (0, 1)
MAX_DEGREE = 32
MAX_BITS = 4096


def normalize(values):
    while len(values) > 1 and not values[-1]:
        values.pop()
    if len(values) > MAX_DEGREE + 1:
        raise ValueError(f'polynomial degree exceeds {MAX_DEGREE}')
    if any(v.bit_length() > MAX_BITS for v in values):
        raise ValueError(f'polynomial coefficient exceeds {MAX_BITS} bits')
    return tuple(values)


def combine(p, op, q):
    if op == '*':
        values = [0] * (len(p) + len(q) - 1)
        for i, a in enumerate(p):
            for j, b in enumerate(q):
                values[i+j] += a*b
    else:
        values = list(p) + [0] * max(0, len(q) - len(p))
        for i, b in enumerate(q):
            values[i] += b if op == '+' else -b
    return normalize(values)


def compose(outer, inner):
    result = (0,)
    for c in reversed(outer):
        result = combine(combine(result, '*', inner), '+', (c,))
    return result


def antidifference(p, step=1):
    """Find integer Q and positive d with Q(x+step)-Q(x) = d*p(x)."""
    if step <= 0:
        raise ValueError('antidifference requires a positive step')
    remainder = list(map(Fraction, p))
    q = [Fraction(0)] * (len(p) + 1)
    # The difference of x**k has leading term k*step*x**(k-1).
    for k in range(len(p), 0, -1):
        q[k] = remainder[k-1] / (k*step)
        for j in range(k):
            remainder[j] -= comb(k, j) * step**(k-j) * q[k]
    d = lcm(*(v.denominator for v in q))
    nums = tuple(int(v*d) for v in q)
    # Verify the identity coefficient by coefficient before emitting code.
    for j, c in enumerate(p):
        if sum(comb(k, j)*step**(k-j)*nums[k] for k in range(j+1, len(nums))) != d*c:
            raise ArithmeticError('invalid polynomial sum identity')
    return nums, d


def horner(coeffs, var):
    while len(coeffs) > 1 and coeffs[-1] == 0:
        coeffs = coeffs[:-1]
    expr = str(coeffs[-1])
    for c in reversed(coeffs[:-1]):
        product = var if expr == '1' else f'{expr} * {var}'
        op = '+' if c > 0 else '-'
        expr = f'({product} {op} {abs(c)})' if c else f'({product})'
    return expr


@dataclass(frozen=True)
class Expression:
    coeffs: tuple[int, ...]
    text: str  # Normalized tokens for the independent iterative backend.


MAP = re.compile(r'\.\s*map\s*\(\s*([A-Za-z_]\w*)\s*=>\s*', re.ASCII)
TOKEN = re.compile(r'([A-Za-z_]\w*|[0-9]+|[()+*-])\s*', re.ASCII)


def parse_map(source, header, priority):
    """Parse a polynomial without evaluating source text or emitting user names."""
    pos = header.end()
    var = header[1]
    tokens = []

    def peek():
        match = TOKEN.match(source, pos)
        return match[1] if match else ''

    def consume():
        nonlocal pos
        match = TOKEN.match(source, pos)
        if not match or len(tokens) >= 128:
            raise ValueError(f'invalid or too long polynomial at character {pos+1}')
        pos = match.end()
        tokens.append(match[1])
        return match[1]

    def atom():
        token = consume()
        if token == var:
            tokens[-1] = 'x'
            return X
        if token == '(':
            value = expression()
            if consume() != ')':
                raise ValueError('missing closing parenthesis')
            return value
        if token == '-' and not peek().isdigit():
            return combine((-1,), '*', atom())
        negative = token == '-'
        if negative:
            token = consume()
        if not token.isdigit() or len(token) > 10:
            raise ValueError('expected lambda variable or i32 literal')
        tokens[-1] = str(int(token))
        value = -int(token) if negative else int(token)
        if not -(2**31) <= value < 2**31:
            raise ValueError('polynomial literal must fit i32')
        return (value,)

    def expression(minimum=1):
        value = atom()
        while priority.get(peek(), 0) >= minimum:
            op = consume()
            value = combine(value, op, expression(priority[op] + 1))
        return value

    coeffs = expression()
    if consume() != ')':
        raise ValueError('expected end of polynomial map')
    return Expression(coeffs, ' '.join(tokens[:-1])), pos


def display(coeffs, name):
    parts = []
    for power in reversed(range(len(coeffs))):
        c = coeffs[power]
        if not c:
            continue
        sign = (' - ' if c < 0 else ' + ') if parts else ('-' if c < 0 else '')
        symbol = (name if power == 1 else f'{name}^{power}') if power else ''
        factor = str(abs(c)) if not power or abs(c) != 1 else ''
        parts.append(sign + factor + ('*' if factor and symbol else '') + symbol)
    return ''.join(parts) or '0'


def shift(coeffs, offset):
    """Coefficients of Q(t+offset), including the extra degree of the sum."""
    return tuple(sum(c * comb(i, j) * offset**(i-j)
                     for i, c in enumerate(coeffs) if i >= j)
                 for j in range(len(coeffs)))
