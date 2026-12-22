"""Incremental Python auto builds. One process owns the last good revision."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
import json
from operator import itemgetter
import re
import sys

from axiom import emit
from frontend import build_ir, parse_ir
from lexer import compiler_line, symbols
from signatures import Reader, read_table


@dataclass(frozen=True)
class Build:
    code: str
    rebuilt: tuple[str, ...]
    reused: tuple[str, ...]
    removed: tuple[str, ...]
    emitted: bool
    lexed_lines: int = 0
    reused_lines: int = 0
    reused_declarations: tuple[str, ...] = ()
    skipped_body_tokens: int = 0


# Axiom tokens never cross CR/LF. Vertical tabs, form feeds and Unicode
# separators are NOT line boundaries, even inside character literals.
NEWLINE = re.compile(r'\r\n?|\n')


def line_spans(source):
    start = 0
    if '\r' not in source:
        # Split only on LF. str.splitlines would split valid character literals.
        for text in source.split('\n'):
            if start == len(source):
                break
            end = start + len(text)
            yield start, end, text
            start = end + 1
        return
    for match in NEWLINE.finditer(source):
        yield start, match.start(), source[start:match.start()]
        start = match.end()
    if start < len(source):
        yield start, len(source), source[start:]


def edited_spans(previous, source, start, end, delta):
    """Resplit only complete lines around the splice, including possible CRLF joins."""
    # Include the previous character in case a new LF pairs with an old CR.
    first = bisect_right(previous, max(0, start - 1), key=itemgetter(0)) - 1
    after = bisect_right(previous, end, key=itemgetter(0))
    left = previous[first][0]
    right = previous[after][0] + delta if after < len(previous) else len(source)
    yield from previous[:first]
    for a, b, text in line_spans(source[left:right]):
        yield left + a, left + b, text
    if delta:
        for i in range(after, len(previous)):
            a, b, text = previous[i]
            yield a + delta, b + delta, text
    else:
        yield from previous[after:]


@dataclass(slots=True)
class Origin:
    offset: int
    number: int

    def token(self, kind, text, start, end, line, column):
        return RelativeToken(kind, text, column, self)


@dataclass(slots=True)
class RelativeToken:
    kind: str
    text: str
    column: int
    origin: Origin

    @property
    def start(self):
        return self.origin.offset + self.column - 1

    @property
    def end(self):
        return self.start + len(self.text)

    @property
    def line(self):
        return self.origin.number


class LineCache:
    def __init__(self):
        self.count = self.hits = 0
        self.by_text = defaultdict(list)
        self.spans = []
        self.moves = []
        self.rows = []
        self.skip = 0
        self.index = 0

    def collect(self, start, stop):
        """Recover the half-open token range only for an invalidated caller."""
        first, left = start
        last, right = stop
        if first == last:
            return self.rows[first][left:right]
        result = self.rows[first][left:]
        for i in range(first + 1, last):
            result.extend(self.rows[i])
        result.extend(self.rows[last][:right])
        return result

    def rollback(self):
        for origin, offset, number in self.moves:
            origin.offset, origin.number = offset, number
        self.moves.clear()

    def scan(self, source, previous, spans=None):
        if spans is None:
            spans = line_spans(source)
        for number, span in enumerate(spans, 1):
            start, end, text = span
            self.spans.append(span)
            rows = self.by_text[text]
            old = previous.by_text.get(text)
            if not old:
                origin = Origin(start, number)
                tokens = []
                row = origin, tokens
                # Keep diagnostics lazy: a syntax error can precede a bad token.
                for token in compiler_line(source, start, end, number, make_token=origin.token):
                    tokens.append(token)
                    if self.skip:
                        self.skip -= 1
                    else:
                        self.index = len(tokens) - 1
                        yield token
            else:
                self.hits += 1
                # Each occurrence owns a separate origin, even for identical lines.
                if len(rows) < len(old):
                    row = old[len(rows)]
                    origin, tokens = row
                    if origin.offset != start or origin.number != number:
                        self.moves.append((origin, origin.offset, origin.number))
                        origin.offset, origin.number = start, number
                else:
                    origin = Origin(start, number)
                    tokens = [RelativeToken(t.kind, t.text, t.column, origin) for t in old[0][1]]
                    row = origin, tokens
                # A matching body can span thousands of cached lines. Advance
                # by token count without visiting the individual tokens.
                size = len(tokens)
                i = self.skip
                while i < size:
                    self.skip = 0
                    self.index = i
                    yield tokens[i]
                    i += 1 + self.skip
                self.skip = i - size
            self.rows.append(tokens)
            rows.append(row)
            self.count += 1


class DeclarationReader(Reader):
    def __init__(self, source, tokens, previous, lines):
        super().__init__(source, {}, tokens)
        self.old_headers, self.old_bodies = previous
        self.headers, self.spans = {}, {}
        self.hits = []
        self.lines = lines
        self.deferred = {}

    def header(self):
        first = self.current
        old = self.old_headers.get(first.text) if first else None
        # The exact match includes the opening brace. A new result type or
        # effect after an otherwise identical prefix must be parsed.
        if old and self.source.startswith(old[0], first.start):
            for token in self.tokens:
                if token.text == '{':
                    self.current = token
                    break
            self.hits.append(first.text)
            self.headers[first.text] = old
            return old[1]
        fields = super().header()
        if self.at('{'):
            self.headers[first.text] = self.source[first.start:self.current.end], fields
        return fields

    def body(self, name):
        opening = self.current
        old = self.old_bodies.get(name)
        if old and opening and self.source.startswith(old[0], opening.start):
            # Exact text through the closing brace fixes the token count.
            # Keep coordinates in this revision, never old token references.
            _, count, leading = old
            lines = self.lines
            start = (lines.count, lines.index + 1)
            lines.skip = count
            self.current = next(self.tokens)
            self.deferred[name] = start, (lines.count, lines.index)
            end = self.take('}').start
            self.spans[name] = old
            return opening.start + leading, end
        start, end = super().body(name)
        self.spans[name] = (self.source[opening.start:end+1],
                            len(self.bodies[name]), start - opening.start)
        return start, end


def keys(source, functions):
    multi = len(functions) > 1
    # Absolute positions can move without changing a valid graph. Preserve
    # internal whitespace because newlines can delimit bindings.
    return {name: (multi, sig.argument, sig.extra, sig.input, sig.result, sig.io,
                   source[sig.body_start:sig.body_end])
            for name, sig in functions.items()}


def invalidate(previous, current, records):
    callers = defaultdict(list)
    for name, (_, children, _) in records.items():
        for child in children:
            callers[child].append(name)
    dirty = {name for name in previous.keys() | current.keys()
             if previous.get(name) != current.get(name)}
    pending = list(dirty)
    while pending:
        for name in callers[pending.pop()]:
            if name not in dirty:
                dirty.add(name)
                pending.append(name)
    return dirty


class Session:
    def __init__(self):
        self._lines = LineCache()
        self._declarations = {}, {}
        self._keys = {}
        self._records = {}
        self._source = self._entry = self._code = None

    def edit(self, start, end, text):
        """Replace [start, end) in the last successful source, in Unicode code points."""
        old = self._source
        if old is None:
            raise ValueError('edit requires a successful initial compile')
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(old):
            raise ValueError('expected integer offsets 0 <= start <= end <= source length')
        if not isinstance(text, str):
            raise ValueError('expected edit text to be a string')
        if end - start == len(text) and old.startswith(text, start):
            return self.compile(old)
        source = old[:start] + text + old[end:]
        spans = edited_spans(self._lines.spans, source, start, end, len(source) - len(old))
        return self._update(source, spans)

    def compile(self, source):
        if source == self._source and self._code is not None:
            return Build(self._code, (), tuple(self._keys), (), False, 0,
                         self._lines.count, tuple(self._keys),
                         sum(span[1] for span in self._declarations[1].values()))
        return self._update(source, None)

    def _update(self, source, spans):
        lines = LineCache()
        try:
            return self._compile(source, lines, spans)
        finally:
            if self._lines is not lines:
                lines.rollback()

    def _compile(self, source, lines, spans):
        tokens = lines.scan(source, self._lines, spans)
        reader = DeclarationReader(source, tokens, self._declarations, lines)
        declarations = read_table(reader), reader.bodies, symbols(False)
        current = keys(source, declarations[0])
        dirty = invalidate(self._keys, current, self._records)
        reuse = {k: v for k, v in self._records.items() if k not in dirty}
        skipped = 0
        for name, bounds in reader.deferred.items():
            if name in reuse:
                skipped += reader.spans[name][1]
            else:
                reader.bodies[name] = lines.collect(*bounds)
        records = {}
        try:
            entry = build_ir(source, *declarations, reuse=reuse, record=records)
        except (ValueError, RecursionError):
            # Cold traversal preserves the first diagnostic if several limits
            # are crossed in different orders during cached dependency replay.
            parse_ir(source)
            raise
        emitted = entry is not self._entry
        code = emit(entry.optimize(), 'auto', 1024) if emitted else self._code
        result = Build(code, tuple(n for n in current if n not in reuse),
                       tuple(n for n in current if n in reuse),
                       tuple(n for n in self._keys if n not in current), emitted,
                       lines.count - lines.hits, lines.hits, tuple(reader.hits), skipped)
        # Commit only after every body (including unused helpers) and emission succeeded.
        lines.moves.clear()
        lines.rows.clear()
        self._declarations = reader.headers, reader.spans
        self._lines = lines
        self._keys, self._records = current, records
        self._source, self._entry, self._code = source, entry, code
        return result


def main():
    session = Session()
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or ('source' in request) == ('edit' in request):
                raise ValueError('expected exactly one of source or edit')
            if 'edit' in request:
                edit = request['edit']
                if not isinstance(edit, dict) or set(edit) != {'start', 'end', 'text'}:
                    raise ValueError('expected edit with start, end and text')
                result = session.edit(edit['start'], edit['end'], edit['text'])
            else:
                if not isinstance(request['source'], str):
                    raise ValueError('expected a source string')
                result = session.compile(request['source'])
            response = dict(ok=True, rebuilt=result.rebuilt, reused=result.reused,
                            removed=result.removed, emitted=result.emitted,
                            lexed_lines=result.lexed_lines, reused_lines=result.reused_lines,
                            reused_declarations=result.reused_declarations,
                            skipped_body_tokens=result.skipped_body_tokens)
            if request.get('code', True):
                response['code'] = result.code
        except (ValueError, RecursionError) as error:
            response = dict(ok=False, error=str(error))
        print(json.dumps(response), flush=True)


if __name__ == '__main__':
    main()
