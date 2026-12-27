"""Read function declarations without parsing their bodies."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Signature:
    name: str
    argument: str
    input: str
    result: str | None
    io: bool
    line: int
    column: int
    body_start: int | None
    body_end: int | None
    extra: tuple[str, ...] = ()

    def __post_init__(self):
        if self.extra and self.input != 'int':
            raise ValueError('multiple arguments require int parameters')
        if len(set((self.argument, *self.extra))) != 1 + len(self.extra):
            raise ValueError(f'duplicate argument in {self.name}')


def position(source, offset):
    """Only used for diagnostics and the seed parser, not per token."""
    prefix = source[:offset].replace('\r\n', '\n').replace('\r', '\n')
    return prefix.count('\n') + 1, len(prefix) - prefix.rfind('\n')


class Reader:
    def __init__(self, source, bodies, tokens=None):
        # bootstrap.py must still be able to import Signature without _lexer.py.
        from src.lexer import compiler_tokens, tokenize
        self.source = source
        self.bodies = bodies
        if tokens is not None:
            self.tokens = iter(tokens)
        elif bodies is not None:
            self.tokens = compiler_tokens(source)
        else:
            self.tokens = tokenize(source, headers_only=True)
        self.current = next(self.tokens, None)

    def fail(self, expected):
        t = self.current
        if t is None:
            line, column = position(self.source, len(self.source))
            actual = 'end of input'
        else:
            line, column, actual = t.line, t.column, repr(t.text)
        raise ValueError(f'{line}:{column}: expected {expected}, got {actual}')

    def at(self, text):
        return self.current is not None and self.current.text == text

    def take(self, text=None):
        if text is not None and not self.at(text):
            self.fail(repr(text))
        token = self.current
        self.current = next(self.tokens, None)
        return token

    def name(self, role):
        # Keep contextual keywords legal where the seed grammar allows a name.
        if self.current is None or self.current.kind not in ('identifier', 'keyword'):
            self.fail(role)
        return self.take().text

    def dtype(self, *, argument=False):
        array = self.at('[')
        if array:
            self.take()
        types = ('i32', 'int', 'str') if argument and not array else ('i32', 'int')
        if self.current is None or self.current.text not in types:
            self.fail(' or '.join(types))
        name = self.take().text
        if array:
            self.take(']')
            return f'[{name}]'
        return name

    def header(self):
        name = self.name('function name')
        self.take('(')
        argument = self.name('argument name')
        self.take(':')
        dtype = self.dtype(argument=True)
        extra = []
        while self.at(','):
            self.take()
            extra.append(self.name('argument name'))
            self.take(':')
            if self.dtype(argument=True) != 'int':
                self.fail('only int parameters in a multi-argument function')
        self.take(')')
        result = None
        if self.at('->'):
            self.take()
            result = self.dtype()
        io = self.at('!')
        if io:
            bang = self.take()
            if not self.at('io') or self.current.start != bang.end:
                self.fail('io immediately after !')
            self.take()
        return name, argument, dtype, result, io, tuple(extra)

    def body(self, name):
        opening = self.take('{')
        if self.bodies is not None:
            depth = 1
            body = []
            while self.current is not None:
                token = self.current
                if token.text == '{':
                    depth += 1
                elif token.text == '}':
                    depth -= 1
                    if not depth:
                        break
                body.append(token)
                self.current = next(self.tokens, None)
            self.bodies[name] = body
        if self.current is None:
            self.fail(f"closing brace for {name} opened at {opening.line}:{opening.column}")
        body_end = self.take('}').start
        body_start = SPACE.match(self.source, opening.end).end()
        return body_start, body_end

    def declaration(self, allow_fragment):
        start = self.take('fn')
        name, argument, dtype, result, io, extra = self.header()
        body_start = body_end = None
        if self.current is not None or not allow_fragment:
            body_start, body_end = self.body(name)
        return Signature(name, argument, dtype, result, io, start.line, start.column,
                         body_start, body_end, extra)


SPACE = re.compile(r'\s*', re.ASCII)


def signatures(source, *, allow_fragment=False, bodies=None, tokens=None):
    return read_table(Reader(source, bodies, tokens), allow_fragment)


def read_table(reader, allow_fragment=False):
    table = {}
    while True:
        sig = reader.declaration(allow_fragment and not table)
        if sig.name in table:
            first = table[sig.name]
            raise ValueError(f'{sig.line}:{sig.column}: duplicate function: {sig.name} '
                             f'(first at {first.line}:{first.column})')
        table[sig.name] = sig
        if reader.current is None:
            return table
