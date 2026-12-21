import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from axiom import emit
from frontend import parse_ir
from incremental import Session

ROOT = Path(__file__).resolve().parent
BASE = (ROOT/'functions.ax').read_text(encoding='utf-8')


def cold(source):
    return emit(parse_ir(source).optimize(), 'auto', 1024)


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        self.session = Session()

    def check(self, src):
        result = self.session.compile(src)
        self.assertEqual(result.code, cold(src))
        return result

    def invalid(self, src):
        with self.assertRaises(ValueError) as expected:
            cold(src)
        with self.assertRaises(ValueError) as actual:
            self.session.compile(src)
        self.assertEqual(str(actual.exception), str(expected.exception))

    def test_reuse_header_across_body_edits(self):
        src = 'fn add(x:int,y:int){x+y} fn main(x:int){add(x,1)}'
        self.assertEqual(self.check(src).reused_declarations, ())
        self.assertEqual(self.check(src).reused_declarations, ('add', 'main'))
        changed = src.replace('x+y', 'x-y')
        expected = cold(changed)
        with patch('signatures.Reader.header', side_effect=AssertionError):
            result = self.session.compile(changed)
        self.assertEqual(result.code, expected)
        self.assertEqual(result.reused_declarations, ('add', 'main'))
        self.assertEqual(result.rebuilt, ('add', 'main'))
        edited = changed.replace('y:int)', 'y:int) -> int ')
        self.assertEqual(self.check(edited).reused_declarations, ('main',))

    def test_reused_body_after_move(self):
        src = (ROOT/'classify.ax').read_text().replace("'9'", "'}'")
        self.check(src)
        helper, main = src.split('\n\n')
        moved = main + '\r\n   ' + helper
        expected = cold(moved)
        with patch('signatures.Reader.body', side_effect=AssertionError):
            result = self.session.compile(moved)
        self.assertEqual(result.code, expected)
        self.assertEqual(result.reused_declarations, ('main', 'category'))
        self.invalid(moved + '\n' + helper)
        self.invalid(moved[:-1])

    def test_bad_headers_and_recovery(self):
        src = 'fn f(x:int){x} fn main(x:int){f(x)}'
        self.check(src)
        for change in [' ! io {', ' -> bad {', ' -> int {oops+', '']:
            self.invalid(src.replace('{', change, 1))
        self.invalid(src.replace('x:int)', 'x:int,x:int)', 1))
        self.assertEqual(self.check('\n'+src).reused_declarations, ('f', 'main'))
        self.assertEqual(self.check('fn main(x:int){x}').reused_declarations, ('main',))
        self.assertEqual(self.check(src).reused_declarations, ('main',))

    def test_diamond_and_source_order(self):
        self.check(BASE)
        changed = BASE.replace('* 2', '* 3')
        self.assertEqual(self.check(changed).rebuilt, ('doubled', 'main'))
        result = self.check(changed.replace('> 0', '> 1'))
        self.assertEqual(result.rebuilt, ('positives', 'total', 'doubled', 'main'))

    def test_unused_and_noop(self):
        self.check(BASE)
        with patch('incremental.build_ir', side_effect=AssertionError):
            self.assertFalse(self.session.compile(BASE).emitted)
        moved = '\n\n'+BASE
        self.assertEqual(self.check(moved).rebuilt, ())
        unused = 'fn unused(n:int){n+1}\n'
        b = self.check(unused + moved)
        self.assertEqual(b.rebuilt, ('unused',))
        self.assertFalse(b.emitted)
        self.invalid(unused.replace('n+1', 'oops') + moved)
        self.assertEqual(self.check(moved).removed, ('unused',))

    def test_changed_dependency_set(self):
        self.check(BASE)
        src = BASE.replace('positives(xs).sum()', 'xs.sum()')
        self.check(src)
        self.assertEqual(self.check(src.replace('> 0', '> 1')).reused, ('total',))
        self.invalid(src.replace('fn positives', 'fn renamed'))
        self.invalid(src.replace('positives(xs).map', 'doubled(xs).map'))
        self.invalid(src.replace('fn total(xs: [i32])', 'fn total(xs: [int])'))

    def test_entry_and_classifier(self):
        self.check('fn f(x:int){x}')
        self.assertEqual(self.check('fn f(x:int){x} fn main(y:int){f(y)}').rebuilt, ('f','main'))
        src = (ROOT/'classify.ax').read_text()
        self.check(src)
        self.assertEqual(self.check(src.replace("'9'", "'8'")).rebuilt, ('category', 'main'))

    def test_error_does_not_publish_partial_changes(self):
        self.check(BASE)
        self.invalid('\n\n'+BASE.replace('total(data)', 'unknown(data)'))
        self.invalid(BASE.replace('fn total', 'fn doubled'))
        self.invalid(BASE + '@')
        self.invalid(BASE.replace('fn total(xs: [i32]) -> int', 'fn total(xs: [i32]) -> int !io'))
        self.assertFalse(self.check(BASE).emitted)
        self.assertEqual(self.check(BASE.replace('* 2', '* 4')).reused, ('positives','total'))

    def test_cached_expansion_cost(self):
        prefix = 'fn f(x:int){x' + '+1'*255 + '} fn main(x:int){'
        def source(n):
            return prefix + '+'.join(['f(x)']*n) + '}'
        self.check(source(252))
        self.invalid(source(253))
        self.assertFalse(self.check(source(252)).emitted)

    def test_depth_across_cache(self):
        helpers = 'fn f0(n:int){n}' + ''.join(
            f'fn f{i}(n:int){{f{i-1}(n)}}' for i in range(1, 64))
        self.check(helpers + 'fn main(n:int){f62(n)}')
        self.invalid(helpers + 'fn main(n:int){f63(n)}')

    def test_stream(self):
        records = [dict(source=BASE, code=False), {}, dict(source=BASE+'@'), dict(source=BASE)]
        out = subprocess.check_output([sys.executable, ROOT/'incremental.py'], text=True,
                                      input=''.join(json.dumps(v)+'\n' for v in records))
        first, bad, error, last = map(json.loads, out.splitlines())
        self.assertNotIn('code', first)
        self.assertFalse(bad['ok'] or error['ok'])
        self.assertFalse(last['emitted'])
        self.assertEqual(last['code'], cold(BASE))


class LineCacheTests(unittest.TestCase):
    def test_edit_reuses_only_previous_success(self):
        from lexer import compiler_line
        session = Session()
        src = 'fn f(x:int){x+1}\nfn main(x:int){f(x)}\n'
        first = session.compile(src)
        self.assertEqual((first.lexed_lines, first.reused_lines), (2, 0))
        with self.assertRaises(ValueError):
            session.compile(src.replace('+1', '+1000').replace('f(x)', 'bad(x)'))
        edited = src.replace('+1', '+1000')
        with patch('incremental.compiler_line', wraps=compiler_line) as scan:
            report = session.compile(edited)
            self.assertEqual(scan.call_count, 1)
        self.assertEqual((report.lexed_lines, report.reused_lines), (1, 1))
        self.assertEqual(report.code, cold(edited))
        self.assertEqual(session.compile(edited).reused_lines, 2)

    def test_reorder_duplicates_and_offsets(self):
        from incremental import LineCache
        from lexer import compiler_tokens
        previous = LineCache()
        for text in ["ab\r\ncd\ncd\r'🙂'", "cd\rcd\r\nab\n'🙂'",
                     "\n\ncd\nab\ncd\n'🙂'\n", "a\vb\fc\t'\u2028'\r\n'\v'\n'\f'",
                     "a\vb\fc\t'\u2028'\n'\v'\r'\f'", "n<\n=1", "n<=1", "n<\n=1"]:
            lines = LineCache()
            actual = [(t.kind, t.text, t.start, t.end, t.line, t.column)
                      for t in lines.scan(text, previous)]
            self.assertEqual(actual, list(compiler_tokens(text)))
            previous = lines

    def test_change_line_endings(self):
        session = Session()
        source = "fn f(n:int){\n let x=n+1\n x*2\n}"
        session.compile(source)
        for separator in ('\r\n', '\r', '\n'):
            changed = source.replace('\n', separator)
            result = session.compile(changed)
            self.assertEqual((result.lexed_lines, result.reused_lines), (0, 4))
            self.assertEqual(result.code, cold(changed))

    def test_first_diagnostic_and_positions(self):
        session = Session()
        valid = 'fn f(n:int){\r\nn+1\n}'
        session.compile(valid)
        for text in ['bad header @', 'fn f(n:int){\r\n n+\n@}', '\n\n'+valid+' @',
                     valid.replace('n:int', 'z:int'), valid.replace('n+1', "'ab'"),
                     'fn f(n:int){\n if n==\'x\n\' {1} else {2}}']:
            with self.assertRaises(ValueError) as expected:
                cold(text)
            with self.assertRaises(ValueError) as actual:
                session.compile(text)
            self.assertEqual(str(actual.exception), str(expected.exception))
        self.assertEqual(session.compile(valid).reused_lines, 3)

    def test_stream_metrics(self):
        src = 'fn f(n:int){\nn+1\n}'
        out = subprocess.check_output([sys.executable, ROOT/'incremental.py'], text=True,
                                      input=''.join(json.dumps({'source': s})+'\n'
                                                    for s in (src, src.replace('1', '2'))))
        second = json.loads(out.splitlines()[1])
        self.assertEqual(second['reused_declarations'], ['f'])
        self.assertEqual((second['lexed_lines'], second['reused_lines']), (1, 2))


class RelativePositionTests(unittest.TestCase):
    def test_longer_prefix_keeps_identical_tokens(self):
        from incremental import LineCache
        from lexer import compiler_tokens
        initial = LineCache()
        row = "if n < '🙂' { n } else { 0 }"
        first = list(initial.scan(row, LineCache()))
        edited = "new_prefix\r\n\n" + row
        updated = LineCache()
        second = list(updated.scan(edited, initial))[1:]
        self.assertEqual(len(first), len(second))
        self.assertTrue(all(a is b for a, b in zip(first, second)))
        self.assertEqual(len({id(t.origin) for t in second}), 1)
        for t, ref in zip(second, list(compiler_tokens(edited))[1:], strict=True):
            self.assertEqual((t.start, t.end, t.line, t.column), ref[2:])
            self.assertEqual(edited[t.start:t.end], t.text)

    def test_duplicate_lines_have_separate_positions(self):
        from incremental import LineCache
        previous = LineCache()
        list(previous.scan('abc', LineCache()))
        # The third edit also reuses the blank line from the second.
        for source, hits in [('abc\nabc\nabc', 3), ('abc\r\n\nabc', 2),
                             ('\rabc\nabc\rabc\nabc', 5)]:
            current = LineCache()
            tokens = list(current.scan(source, previous))
            self.assertEqual(len({id(t.origin) for t in tokens}), len(tokens))
            self.assertEqual([t.start for t in tokens],
                             [i for i in range(len(source)) if source.startswith('abc', i)])
            self.assertEqual(current.hits, hits)
            previous = current

    def test_rollback_after_error_and_emit_failure(self):
        session = Session()
        src = 'fn f(x:int){x+1}\nfn main(x:int){f(x)}'
        session.compile(src)
        row = session._lines.by_text['fn main(x:int){f(x)}'][0]
        token = row[1][0]
        before = token.line, token.start, token.end
        with self.assertRaises(ValueError):
            session.compile('\r\n' + src + '\n@')
        self.assertEqual((token.line, token.start, token.end), before)
        with patch('incremental.emit', side_effect=ValueError('test')):
            with self.assertRaisesRegex(ValueError, 'test'):
                session.compile(src.replace('+1', '+1000'))
        self.assertEqual((token.line, token.start, token.end), before)
        self.assertFalse(session.compile(src).emitted)
        self.assertEqual(session.compile('\n'+src).code, cold(src))
        self.assertEqual(token.line, 3)

    def test_shifted_pipeline_and_diagnostic(self):
        session = Session()
        session.compile(BASE)
        edited = '\r\n\n' + BASE.replace('> 0', '> -1000000')
        self.assertEqual(session.compile(edited).code, cold(edited))
        bad = edited.replace('fn main(data:', 'fn main(other:')
        with self.assertRaises(ValueError) as expected:
            cold(bad)
        with self.assertRaises(ValueError) as actual:
            session.compile(bad)
        self.assertEqual(str(actual.exception), str(expected.exception))
