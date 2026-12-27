"""Axiom source tokens with half-open code point spans."""
from collections import namedtuple
from dataclasses import dataclass, fields
from functools import lru_cache
import re
import string

from src.conditions import CHAR

DIGIT, NAME, SPACE, QUOTE = 1, 2, 3, 4
OPERATOR, PUNCTUATION = -1, -2
KEYWORDS = {'fn', 'let', 'if', 'else'}
PAIRS = {'->', '=>', '==', '!=', '>=', '<='}
PAIR_START = frozenset(pair[0] for pair in PAIRS)
CHARACTER = re.compile(CHAR)
# In function bodies only braces, quotes, newlines and invalid input need
# individual attention when reading signatures. Never skip an unknown symbol.
BODY_RUN = re.compile(r'[A-Za-z_0-9 \t\v\f+*!=<>()\[\]:,;.-]+')


# Compute the Axiom classifier once per ASCII value, not once per occurrence.
@lru_cache(maxsize=2)
def classes(seed):
    if seed:
        # Regeneration must work without the generated classifier.
        table = dict.fromkeys(string.ascii_letters + '_', NAME)
        table.update(dict.fromkeys(string.digits, DIGIT))
        table.update(dict.fromkeys(string.whitespace, SPACE))
        table[chr(39)] = QUOTE
        return table
    from src._lexer import main as lex_class
    return {chr(i): lex_class(i) for i in range(128)}


@lru_cache(maxsize=2)
def symbols(seed=False):
    """Positive entries are infix binding powers. Zero means not a symbol."""
    if seed:
        table = dict.fromkeys('=!<>%', OPERATOR)
        table.update(dict.fromkeys('()[]{}:,;.', PUNCTUATION))
        table.update({'+': 1, '-': 1, '*': 2})
        return table
    from src._symbols import main as symbol
    return {chr(i): code for i in range(128) if (code := symbol(i))}


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    start: int
    end: int
    line: int
    column: int


# Keep the public dataclass for tokens/asdict. The compiler only reads fields.
_CompactToken = namedtuple('_CompactToken', [f.name for f in fields(Token)])


def tokenize(source, *, braces_only=False, headers_only=False, seed=False):
    """Scan once. Lines and columns start at one. CRLF is one line break."""
    return _scan(source, Token, braces_only, headers_only, seed)


def compiler_tokens(source):
    return _scan(source, _CompactToken, False, False, False)


def compiler_line(source, offset, end, line, *, make_token=_CompactToken):
    """Scan one complete physical line, preserving absolute token spans."""
    return _scan(source, make_token, False, False, False, offset, end, line)


def _scan(source, make_token, braces_only, headers_only, seed, offset=0, end=None, line=1):
    # In header mode, leave the body to the expression parser. Still scan
    # literals and nested braces, but emit only the outer pair of braces.
    depth = 0
    classify = classes(seed).get
    symbol = symbols(seed).get
    i = line_start = offset
    size = len(source) if end is None else end
    while i < size:
        if depth and (run := BODY_RUN.match(source, i)):
            i = run.end()
            continue
        c = source[i]
        group = classify(c)
        if group == SPACE:
            i += 1
            if c in '\r\n':
                if c == '\r' and source.startswith('\n', i):
                    i += 1
                line += 1
                line_start = i
            continue

        start = i
        column = start - line_start + 1
        i += 1
        if group == NAME:
            while i < size and classify(source[i]) in (NAME, DIGIT):
                i += 1
            if braces_only or depth:
                continue
            text = source[start:i]
            kind = 'keyword' if text in KEYWORDS else 'identifier'
        elif group == DIGIT:
            while i < size and classify(source[i]) == DIGIT:
                i += 1
            kind = 'integer'
        elif group == QUOTE:
            match = CHARACTER.match(source, start)
            if not match:
                raise ValueError(f'{line}:{column}: invalid character literal')
            i = match.end()
            kind = 'character'
        elif c in PAIR_START and source[start:i+1] in PAIRS:
            i += 1
            kind = 'operator'
        elif code := symbol(c):
            kind = 'punctuation' if code == PUNCTUATION else 'operator'
        else:
            raise ValueError(f'{line}:{column}: unexpected character {c!r}')
        if headers_only:
            if c == '{':
                depth += 1
                if depth > 1:
                    continue
            elif c == '}' and depth:
                depth -= 1
                if depth:
                    continue
            elif depth:
                continue
        if not braces_only or c in '{}':
            if group != NAME:
                text = source[start:i]
            yield make_token(kind, text, start, i, line, column)
