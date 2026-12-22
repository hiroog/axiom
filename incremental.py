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


def function_key(source, sig, multi):
    # Absolute positions can move without changing a valid graph. Preserve
    # internal whitespace because newlines can delimit bindings.
    return (multi, sig.argument, sig.extra, sig.input, sig.result, sig.io,
            source[sig.body_start:sig.body_end])


def keys(source, functions):
    return {name: function_key(source, sig, len(functions) > 1)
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
        self._functions = {}
        self._isolated = {}
        self._pending = None
        self._records = {}
        self._source = self._entry = self._code = None

    def edit(self, start, end, text):
        """Replace [start, end) in the last successful source, in Unicode code points."""
        if self._source is None:
            raise ValueError('edit requires a successful initial compile')
        size = len(self._source)
        if self._pending:
            _, old_line, new_line = self._pending
            size += len(new_line) - len(old_line)
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= size:
            raise ValueError('expected integer offsets 0 <= start <= end <= source length')
        if not isinstance(text, str):
            raise ValueError('expected edit text to be a string')
        if '\r' not in text and '\n' not in text:
            result = self._local_edit(start, end, text)
            if result is not None:
                return result
        old = self._materialize()
        if end - start == len(text) and old.startswith(text, start):
            return self._unchanged()
        source = old[:start] + text + old[end:]
        spans = None
        if not self._pending:
            spans = edited_spans(self._lines.spans, source, start, end, len(source) - len(old))
        return self._update(source, spans)

    def _materialize(self):
        if not self._pending:
            return self._source
        left, original, line = self._pending
        return self._source[:left] + line + self._source[left + len(original):]

    def _unchanged(self):
        return Build(self._code, (), tuple(self._keys), (), False, 0,
                     self._lines.count, tuple(self._keys),
                     sum(span[1] for span in self._declarations[1].values()))

    def compile(self, source):
        if self._code is not None and source == self._materialize():
            return self._unchanged()
        return self._update(source, None)

    def _local_edit(self, start, end, text):
        # Only one replacement line is held against the last full snapshot.
        # The original line index remains valid up to and including its start.
        spans = self._lines.spans
        i = bisect_right(spans, self._pending[0] if self._pending else start,
                         key=itemgetter(0)) - 1
        left, right, original = spans[i]
        line = self._pending[2] if self._pending else original
        if not left <= start <= end <= left + len(line):
            return None
        if end - start == len(text) and line.startswith(text, start - left):
            return self._unchanged()
        # The complete function must occupy this line alone. Keep both braces
        # intact so no declaration outside the line can change meaning.
        name = self._isolated.get(i)
        if name is None:
            return None
        sig = self._functions[name]
        body = self._declarations[1][name][0]
        close = sig.body_end + len(line) - len(original)
        opening = close - len(body) + 1
        if not opening < start <= end <= close:
            return None
        changed = line[:start-left] + text + line[end-left:]
        stop = spans[i+1][0] if i+1 < len(spans) else len(self._source)
        local = changed + self._source[right:stop]
        cache = LineCache()
        reader = DeclarationReader(local, cache.scan(local, LineCache()), self._declarations, cache)
        try:
            table = read_table(reader)
            if tuple(table) != (name,):
                return None
            current = self._keys.copy()
            current[name] = function_key(local, table[name], len(current) > 1)
            reuse = self._records.copy()
            if current[name] != self._keys[name]:
                del reuse[name]
            # Other functions replay their checked graphs. Only the new
            # signature and its tokens need positions in the local string.
            functions = self._functions | table
            records = {}
            entry = build_ir(local, functions, reader.bodies, symbols(False),
                             reuse=reuse, record=records)
        except (ValueError, RecursionError):
            # Re-run with global coordinates for canonical diagnostics.
            return None
        emitted = entry is not self._entry
        code = emit(entry.optimize(), 'auto', 1024) if emitted else self._code
        skipped = sum(span[1] for n, span in self._declarations[1].items() if n != name)
        result = Build(code, () if name in reuse else (name,),
                       tuple(n for n in current if n in reuse), (), emitted,
                       1, self._lines.count - 1, tuple(current), skipped)
        # Publish only after successful emission. A complete function line
        # is unique by name, so its cache key has exactly one occurrence.
        del self._lines.by_text[line]
        self._lines.by_text[changed] = cache.by_text[changed]
        self._pending = left, original, changed
        self._declarations[1][name] = reader.spans[name]
        self._keys, self._records = current, records
        self._entry, self._code = entry, code
        return result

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
        self._functions = declarations[0]
        called = {child for _, children, _ in records.values() for child in children}
        self._isolated = {}
        for name, sig in self._functions.items():
            index = sig.line - 1
            left, right, line = lines.spans[index]
            if (name not in called and sig.body_end < right
                    and not line[:sig.column-1].strip()
                    and not line[sig.body_end-left+1:].strip()):
                self._isolated[index] = name
        self._pending = None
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
