"""Local, bounded collection of numeric candidates. Proofs are never imported."""
from fractions import Fraction
import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from src.discovery import MAX_BITS, MAX_DEGREE
from src.generalize import WINDOW

FORMAT = 'axiom-polynomials-v1'
ADAPTIVE = 'axiom-polynomials-v2'
MAX_BYTES = 256 * 1024
MAX_RULES = 128


def decode(row):
    if type(row) is not list or not 1 <= len(row) <= MAX_DEGREE + 1:
        raise ValueError('invalid polynomial in rules')
    result = []
    for pair in row:
        if (type(pair) is not list or len(pair) != 2 or
                any(type(x) is not int or x.bit_length() > MAX_BITS for x in pair)
                or pair[1] <= 0):
            raise ValueError('invalid rational in rules')
        result.append(Fraction(*pair))
    if len(result) > 1 and not result[-1]:
        raise ValueError('unexpected trailing zero in rules')
    return tuple(result)


def read_rules(path):
    return read_book(path)[0]


def read_book(path):
    try:
        with Path(path).open('rb') as f:
            raw = f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return (), ()
    if len(raw) > MAX_BYTES:
        raise ValueError('rules file too large')
    data = json.loads(raw.decode('utf-8'))
    if type(data) is not dict:
        raise ValueError('unsupported rules file')
    if data.get('format') == FORMAT and set(data) == {'format', 'rules'}:
        history = []
    elif data.get('format') == ADAPTIVE and set(data) == {'format', 'rules', 'history'}:
        history = data['history']
        if (type(history) is not list or len(history) > WINDOW or
                any(type(v) is not int or v not in (0, 1) for v in history)):
            raise ValueError('invalid search history')
    else:
        raise ValueError('unsupported rules file')
    if type(data['rules']) is not list or len(data['rules']) > MAX_RULES:
        raise ValueError('unsupported rules file')
    return tuple(map(decode, data['rules'])), tuple(history)


def remember(path, rules, pieces, history=()):
    updated = list(rules)
    for piece in pieces:
        if piece.attempts:
            history = (*history, int(piece.proposal is not None))[-WINDOW:]
        if piece.proposal:
            # Search the most recently useful sources before unrelated formulas.
            for poly in reversed(piece.proposal.sources):
                updated.remove(poly)
                updated.append(poly)
        if piece.coeffs not in updated:
            updated.append(piece.coeffs)
    if len(updated) == len(rules) and not any(p.attempts for p in pieces):
        return
    rows = [[[x.numerator, x.denominator] for x in poly]
            for poly in updated[-MAX_RULES:]]
    while rows:
        data = {'format': FORMAT, 'rules': rows}
        if history:
            data.update(format=ADAPTIVE, history=history)
        raw = json.dumps(data).encode('ascii')
        if len(raw) <= MAX_BYTES:
            break
        rows.pop(0)
    else:
        return
    f = NamedTemporaryFile(dir=Path(path).parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(raw)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
