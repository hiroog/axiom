"""Incremental Python auto builds. One process owns the last good revision."""
from collections import defaultdict
from dataclasses import dataclass
import json
import sys

from axiom import emit
from frontend import build_ir, parse_ir, read_declarations


@dataclass(frozen=True)
class Build:
    code: str
    rebuilt: tuple[str, ...]
    reused: tuple[str, ...]
    removed: tuple[str, ...]
    emitted: bool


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
        self._keys = {}
        self._records = {}
        self._source = self._entry = self._code = None

    def compile(self, source):
        if source == self._source and self._code is not None:
            return Build(self._code, (), tuple(self._keys), (), False)
        declarations = read_declarations(source)
        current = keys(source, declarations[0])
        dirty = invalidate(self._keys, current, self._records)
        reuse = {k: v for k, v in self._records.items() if k not in dirty}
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
                       tuple(n for n in self._keys if n not in current), emitted)
        # Commit only after every body (including unused helpers) and emission succeeded.
        self._keys, self._records = current, records
        self._source, self._entry, self._code = source, entry, code
        return result


def main():
    session = Session()
    for line in sys.stdin:
        try:
            request = json.loads(line)
            if not isinstance(request, dict) or not isinstance(request.get('source'), str):
                raise ValueError('expected a JSON object with a source string')
            result = session.compile(request['source'])
            response = dict(ok=True, rebuilt=result.rebuilt, reused=result.reused,
                            removed=result.removed, emitted=result.emitted)
            if request.get('code', True):
                response['code'] = result.code
        except (ValueError, RecursionError) as error:
            response = dict(ok=False, error=str(error))
        print(json.dumps(response), flush=True)


if __name__ == '__main__':
    main()
