"""Incremental Python auto builds. One process owns the last good revision."""
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import json
from operator import itemgetter
import re
import sys

from axiom import emit
from src.frontend import build_ir, parse_body, parse_ir
from src.lexer import compiler_line, symbols
from src.signatures import Reader, read_table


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

    def scan(self, source, previous, spans=None, *, available=None):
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
                # A local rebuild borrows only its share of each text bucket.
                # Other identical lines still need independent token origins.
                limit = len(old) if available is None else available[text]
                if len(rows) < limit:
                    row = old[len(rows)] if available is None else old[-limit + len(rows)]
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


def check_helper(source, sig, tokens, functions, records):
    """Speculatively inline unchanged callees and record the new direct edges."""
    children = {}
    cost = 0

    def charge(amount=1):
        nonlocal cost
        cost += amount
        if cost > 65536:
            raise ValueError('function expansion exceeds 65536 operations')

    def cached_call(name, *, allow_io):
        if (name == sig.name or name not in records or functions[name].io
                or functions[name].input != 'int'):
            raise ValueError('requires dependency traversal')
        children.setdefault(name, None)
        return records[name][0]

    try:
        graph = parse_body(source, sig, tokens, False, True, cached_call, charge,
                           symbols(False), False)
    except (ValueError, RecursionError):
        # Let the regular traversal handle new dependencies and diagnostics.
        return None
    # build_ir replays these edges even on an equal graph. A new indirect
    # cycle, nesting overflow or excessive expansion aborts before publication.
    return graph, tuple(children), cost


@dataclass(slots=True)
class Pending:
    name: str
    left: int
    stop: int
    source: str
    counts: Counter
    callers: dict = field(default_factory=dict)

    @property
    def delta(self):
        return len(self.source) - (self.stop - self.left)


# For large bodies covering most of the file, maintaining a second set
# of line counts can cost more than walking the remaining lines.
LARGE_FUNCTION_LINES = 256


class Session:
    def __init__(self):
        self._lines = LineCache()
        self._declarations = {}, {}
        self._keys = {}
        self._functions = {}
        self._isolated = []
        self._pending = None
        self._records = {}
        self._source = self._entry = self._code = None

    def edit(self, start, end, text):
        """Replace [start, end) in the last successful source, in Unicode code points."""
        if self._source is None:
            raise ValueError('edit requires a successful initial compile')
        size = len(self._source)
        if self._pending:
            size += self._pending.delta
        if type(start) is not int or type(end) is not int or not 0 <= start <= end <= size:
            raise ValueError('expected integer offsets 0 <= start <= end <= source length')
        if not isinstance(text, str):
            raise ValueError('expected edit text to be a string')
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

    def edit_many(self, edits):
        """Apply non-overlapping edits in last-successful-source coordinates."""
        if self._source is None:
            raise ValueError('edits require a successful initial compile')
        if not isinstance(edits, list) or not edits:
            raise ValueError('expected a nonempty list of edits')
        old = self._materialize()
        for edit in edits:
            if not isinstance(edit, dict) or set(edit) != {'start', 'end', 'text'}:
                raise ValueError('expected edit with start, end and text')
            start, end = edit['start'], edit['end']
            if (type(start) is not int or type(end) is not int
                    or not 0 <= start <= end <= len(old) or not isinstance(edit['text'], str)):
                raise ValueError('invalid edit range or text')
        parts = []
        cursor = 0
        previous = -1
        for edit in sorted(edits, key=itemgetter('start')):
            start = edit['start']
            if start < cursor or start == previous:
                raise ValueError('edits must not overlap or share a start offset')
            parts.extend((old[cursor:start], edit['text']))
            previous, cursor = start, edit['end']
        parts.append(old[cursor:])
        return self.compile(''.join(parts))

    def _materialize(self):
        if not self._pending:
            return self._source
        part = self._pending
        return self._source[:part.left] + part.source + self._source[part.stop:]

    def _unchanged(self):
        return Build(self._code, (), tuple(self._keys), (), False, 0,
                     self._lines.count, tuple(self._keys),
                     sum(span[1] for span in self._declarations[1].values()))

    def compile(self, source):
        if self._code is not None and source == self._materialize():
            return self._unchanged()
        return self._update(source, None)

    def _plan(self, source, current, functions, get_body, overrides=None):
        """Check affected helpers bottom-up against a single new revision."""
        dirty = invalidate(self._keys, current, self._records)
        if len(current) < 2 or current.keys() != self._keys.keys():
            return dirty, {}
        edited = {n for n in dirty if current[n] != self._keys[n]}
        if any(current[n][:-1] != self._keys[n][:-1] for n in edited):
            return dirty, {}

        # Never use an old graph for a potentially changed callee. A new edge
        # to a not-yet-checked function falls back to normal traversal.
        latest = {n: r for n, r in self._records.items() if n not in dirty}
        checked = {}
        changed = set()
        # build_ir records callees before callers in the last successful build.
        for name, old in self._records.items():
            if name not in dirty:
                continue
            previous, children, _ = old
            if name not in edited and changed.isdisjoint(children):
                dirty.remove(name)
                latest[name] = old
                continue
            sig = functions[name]
            if name != 'main' and not sig.io and sig.input == 'int':
                tokens = get_body(name)
                if len(tokens) <= 64:
                    text = overrides.get(name, source) if overrides else source
                    record = check_helper(text, sig, tokens, functions, latest)
                    if record is not None:
                        checked[name] = latest[name] = record
                        if record[0] == previous:
                            # Refresh edges and costs but stop this path.
                            continue
            changed.add(name)
        return dirty, checked

    def _caller_tokens(self, sig):
        # The edited function occupies separate lines. Caller lines still
        # exist in the snapshot, but their pooled origins may have moved.
        tokens = []
        spans = self._lines.spans
        for index in range(sig.line - 1, len(spans)):
            offset, end, text = spans[index]
            if end > sig.body_start:
                origin = Origin(offset, index + 1)
                for t in self._lines.by_text[text][0][1]:
                    if sig.body_start <= offset + t.column - 1 < sig.body_end:
                        tokens.append(RelativeToken(t.kind, t.text, t.column, origin))
            if end >= sig.body_end:
                break
        return tokens

    def _local_edit(self, start, end, text):
        # All coordinates outside the active function refer to the snapshot.
        # Switch back to a full update when the edit leaves that function.
        part = self._pending
        if part:
            name = part.name
        else:
            index = bisect_right(self._isolated, start, key=itemgetter(0)) - 1
            if index < 0:
                return None
            left, stop, name, first, after = self._isolated[index]
        close = self._functions[name].body_end + (part.delta if part else 0)
        opening = close - len(self._declarations[1][name][0]) + 1
        if not opening < start <= end <= close:
            return None
        if not part:
            counts = Counter(row[2] for row in self._lines.spans[first:after])
            part = Pending(name, left, stop, self._source[left:stop], counts)
        a, b = start - part.left, end - part.left
        if b - a == len(text) and part.source.startswith(text, a):
            return self._unchanged()
        local = part.source[:a] + text + part.source[b:]
        cache = LineCache()
        try:
            tokens = cache.scan(local, self._lines, available=part.counts)
            reader = DeclarationReader(local, tokens, self._declarations, cache)
            table = read_table(reader)
            if tuple(table) != (name,):
                return None
            current = self._keys.copy()
            current[name] = function_key(local, table[name], len(current) > 1)
            functions = self._functions | table
            callers = part.callers.copy()

            def caller_body(caller):
                if caller == name:
                    return reader.bodies[name]
                if caller not in callers:
                    callers[caller] = self._caller_tokens(self._functions[caller])
                return callers[caller]

            dirty, checked = self._plan(self._source, current, functions, caller_body,
                                        overrides={name: local})
            reuse = {k: v for k, v in self._records.items() if k not in dirty}
            for caller in dirty - {name} - checked.keys():
                reader.bodies[caller] = caller_body(caller)
            records = {}
            entry = build_ir(self._source, functions, reader.bodies, symbols(False),
                             reuse=reuse | checked, record=records, source_overrides={name: local})
        except (ValueError, RecursionError):
            # Re-run with global coordinates for canonical diagnostics.
            return None
        finally:
            # Local positions are temporary, even after successful parsing.
            cache.rollback()
        emitted = entry is not self._entry
        code = emit(entry.optimize(), 'auto', 1024) if emitted else self._code
        skipped = sum(span[1] for n, span in self._declarations[1].items() if n != name and n in reuse)
        counts = Counter({t: len(rows) for t, rows in cache.by_text.items()})
        total = self._lines.count - part.counts.total() + cache.count
        lexed = cache.count - cache.hits
        result = Build(code, tuple(n for n in current if n in dirty),
                       tuple(n for n in current if n in reuse), (), emitted,
                       lexed, total - lexed, tuple(current), skipped)
        # Publish after emission. Only the touched buckets can change size.
        for t, count in part.counts.items():
            if count > counts[t]:
                bucket = self._lines.by_text[t]
                del bucket[counts[t] - count:]
                if not bucket:
                    del self._lines.by_text[t]
        for t, rows in cache.by_text.items():
            if len(rows) > part.counts[t]:
                self._lines.by_text[t].extend(rows[part.counts[t]:])
        self._lines.count = total
        self._pending = Pending(name, part.left, part.stop, local, counts, callers)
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

        def caller_body(name):
            if name not in reader.bodies:
                reader.bodies[name] = lines.collect(*reader.deferred[name])
            return reader.bodies[name]

        dirty, checked = self._plan(source, current, declarations[0], caller_body)
        reuse = {k: v for k, v in self._records.items() if k not in dirty}
        skipped = 0
        for name in reader.deferred:
            if name in reuse:
                skipped += reader.spans[name][1]
            else:
                caller_body(name)
        records = {}
        try:
            entry = build_ir(source, *declarations, reuse=reuse | checked, record=records)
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
        self._isolated = []
        for name, sig in self._functions.items():
            first = sig.line - 1
            left, _, head = lines.spans[first]
            after = bisect_right(lines.spans, sig.body_end, key=itemgetter(0))
            length = after - first
            if length >= LARGE_FUNCTION_LINES and length * 2 > lines.count:
                continue
            last, _, tail = lines.spans[after - 1]
            if not head[:sig.column-1].strip() and not tail[sig.body_end-last+1:].strip():
                stop = lines.spans[after][0] if after < lines.count else len(source)
                self._isolated.append((left, stop, name, first, after))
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
            if not isinstance(request, dict) or len(request.keys() & {'source', 'edit', 'edits'}) != 1:
                raise ValueError('expected exactly one of source, edit or edits')
            if 'edits' in request:
                result = session.edit_many(request['edits'])
            elif 'edit' in request:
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
