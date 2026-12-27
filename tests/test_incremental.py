import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from axiom import emit
from src.frontend import parse_ir
from incremental import Session

ROOT = Path(__file__).resolve().parents[1]
BASE = (ROOT/'examples/functions.ax').read_text(encoding='utf-8')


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
        with patch('src.signatures.Reader.header', side_effect=AssertionError):
            result = self.session.compile(changed)
        self.assertEqual(result.code, expected)
        self.assertEqual(result.reused_declarations, ('add', 'main'))
        self.assertEqual(result.rebuilt, ('add', 'main'))
        edited = changed.replace('y:int)', 'y:int) -> int ')
        self.assertEqual(self.check(edited).reused_declarations, ('main',))

    def test_reused_body_after_move(self):
        src = (ROOT/'examples/classify.ax').read_text().replace("'9'", "'}'")
        self.check(src)
        helper, main = src.split('\n\n')
        moved = main + '\r\n   ' + helper
        expected = cold(moved)
        with patch('src.signatures.Reader.body', side_effect=AssertionError):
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

    def test_skip_cached_body_without_collecting_tokens(self):
        from benchmarks.bench_incremental import long_suffix
        first, second = long_suffix(100)
        self.assertEqual(self.check(first).skipped_body_tokens, 0)
        with patch('incremental.LineCache.collect', side_effect=AssertionError):
            self.assertEqual(self.check(second).skipped_body_tokens, 601)
            self.assertEqual(self.check(second).skipped_body_tokens, 604)
            self.assertEqual(self.check(first).skipped_body_tokens, 601)

    def test_interior_row_is_skipped_as_a_unit(self):
        class UnreadableTokens(list):
            def __iter__(self):
                raise AssertionError('visited cached body')

            def __getitem__(self, key):
                raise AssertionError('indexed cached body')

        src = 'fn main(x:int){x+1}\nfn f(x:int){\nx+42\n}'
        self.check(src)
        rows = self.session._lines.by_text['x+42']
        origin, tokens = rows[0]
        rows[0] = origin, UnreadableTokens(tokens)
        self.assertEqual(self.check(src.replace('+1', '+100')).skipped_body_tokens, 3)

    def test_deferred_caller_across_line_boundaries(self):
        helper = 'fn inc(x:int){x+1}'
        other = 'fn unused(x:int){x+2}'
        for sep in (' ', '\n', '\r\n', '\r'):
            with self.subTest(sep=sep):
                self.session = Session()
                main = sep.join(['fn main(x:int){', '', 'let y=inc(x)', 'y+inc(x)', '}'])
                if sep == ' ':
                    main = 'fn main(x:int){inc(x)+inc(x)}'
                src = helper + ' ' + main + ' ' + other
                self.check(src)
                edited = src.replace('x+1', 'x+1000')
                result = self.check(edited)
                self.assertEqual(result.rebuilt, ('inc', 'main'))
                self.assertEqual(result.skipped_body_tokens, 3)
                self.invalid(edited.replace('inc(x:int)', 'inc(x:int,y:int)'))
                moved = '\n' + other + sep + main + sep + helper
                self.assertEqual(self.check(moved).skipped_body_tokens, 3)

    def test_skip_adjacent_bodies_and_recover_after_error(self):
        src = 'fn a(x:int){x}fn b(x:int){x+2}fn main(x:int){a(x)+b(x)}'
        self.check(src)
        self.invalid('\n' + src + '@')
        self.invalid(src.replace('x+2', 'x+'))
        self.assertEqual(self.check('\n' + src).skipped_body_tokens, 13)
        self.assertEqual(self.check(src.replace('x+2', 'x-3')).skipped_body_tokens, 1)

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
        src = (ROOT/'examples/classify.ax').read_text()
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
        from src.lexer import compiler_line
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
        from src.lexer import compiler_tokens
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
        self.assertEqual(second['skipped_body_tokens'], 0)
        self.assertEqual(second['reused_declarations'], ['f'])
        self.assertEqual((second['lexed_lines'], second['reused_lines']), (1, 2))


class RelativePositionTests(unittest.TestCase):
    def test_longer_prefix_keeps_identical_tokens(self):
        from incremental import LineCache
        from src.lexer import compiler_tokens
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


class EditTests(unittest.TestCase):
    def test_unicode_and_sequential_changes(self):
        src = (ROOT/'examples/classify.ax').read_text().replace("'9'", "'🙂'")
        session, full = Session(), Session()
        self.assertEqual(session.compile(src), full.compile(src))
        for old, new in [("'A'", "'B'"), ('fn main', '\r\nfn main'),
                         ('\r\n', ''), ('🙂', '9'), ('9', '9')]:
            start = src.index(old)
            result = session.edit(start, start + len(old), new)
            src = src[:start] + new + src[start + len(old):]
            self.assertEqual(result, full.compile(src))
            self.assertEqual(result.code, cold(src))
        self.assertEqual(session.edit(0, len(src), BASE), full.compile(BASE))
        self.assertEqual(session.edit(len(BASE), len(BASE), '\n'), full.compile(BASE + '\n'))

    def test_only_split_local_lines(self):
        from incremental import line_spans
        from benchmarks.bench_incremental import long_suffix
        first, second = long_suffix()
        session = Session()
        session.compile(first)
        pos = first.index('+1') + 2
        with patch('incremental.line_spans', wraps=line_spans) as split:
            result = session.edit(pos, pos, '0')
        split.assert_called_once_with(second[:second.index('\n') + 1])
        self.assertEqual(result.code, cold(second))
        self.assertEqual(result.reused_lines, 2003)

    def test_splice_every_newline_boundary(self):
        from incremental import line_spans, edited_spans
        for old in ('a\r\nb\rc\n', '\r\n\n\r', 'a\nb', 'a\r', '🙂\n\v\f'):
            spans = list(line_spans(old))
            for i in range(len(old)+1):
                for j in range(i, len(old)+1):
                    for text in ('', '\n', '\r', '\r\n', 'x\ny'):
                        new = old[:i] + text + old[j:]
                        actual = edited_spans(spans, new, i, j, len(new)-len(old))
                        self.assertEqual(list(actual), list(line_spans(new)), (old, i, j, text))

    def test_invalid_edit_keeps_successful_base(self):
        session = Session()
        with self.assertRaises(ValueError):
            session.edit(0, 0, BASE)
        session.compile(BASE)
        for args in [(-1, 0, ''), (1, 0, ''), (0, len(BASE)+1, ''), (False, 1, ''),
                     (0, 1.0, ''), (0, 1, None), (0, len(BASE), '')]:
            with self.assertRaises(ValueError):
                session.edit(*args)
        with self.assertRaises(ValueError) as expected:
            cold('\r\n' + BASE + '@')
        with self.assertRaises(ValueError) as actual:
            session.edit(0, len(BASE), '\r\n' + BASE + '@')
        self.assertEqual(str(actual.exception), str(expected.exception))
        offset = BASE.index('* 2') + 2
        self.assertEqual(session.edit(offset, offset+1, '300').code,
                         cold(BASE.replace('* 2', '* 300')))

    def test_edit_stream(self):
        src = 'fn f(n:int){n+1}'
        pos = src.index('1')
        edit = dict(start=pos, end=pos+1, text='20')
        requests = [dict(edit=edit), dict(source=src, code=False), dict(source=src, edit=edit),
                    dict(edit={}), dict(edit=None), dict(edit=dict(edit, text='@')),
                    dict(edit=edit), dict(edit=dict(edit, end=pos+2, text='1'), code=False)]
        out = subprocess.check_output([sys.executable, ROOT/'incremental.py'], text=True,
                                      input=''.join(json.dumps(r)+'\n' for r in requests))
        results = list(map(json.loads, out.splitlines()))
        self.assertEqual([r['ok'] for r in results], [False, True, False, False, False,
                                                       False, True, True])
        self.assertEqual(results[-2]['code'], cold(src.replace('1', '20')))
        self.assertNotIn('code', results[-1])


class LocalEditTests(unittest.TestCase):
    def test_repeated_edits_never_walk_the_suffix(self):
        from benchmarks.bench_incremental import long_suffix
        src = long_suffix()[0]
        session = Session()
        session.compile(src)
        cache = session._lines
        pos = src.index('+1') + 1
        with patch.object(session, '_materialize', side_effect=AssertionError), \
             patch.object(session, '_update', side_effect=AssertionError):
            for before, after in [('1', '10000'), ('10000', '2'), ('2', '2'), ('2', '1')]:
                result = session.edit(pos, pos + len(before), after)
                src = src[:pos] + after + src[pos + len(before):]
                self.assertEqual(result.code, cold(src))
                self.assertIs(cache, session._lines)
                self.assertEqual(result.reused_lines, 2004 if before == after else 2003)
        self.assertFalse(session.compile(src).emitted)

    def test_dependency_changes_and_switch_to_another_line(self):
        src = 'fn a(x:int){x+1}\r\n  fn main(x:int){a(x)} \r\nfn b(x:int){x+2}'
        s, full = Session(), Session()
        s.compile(src)
        full.compile(src)
        for before, after in [('a(x)', 'b(x)+10'), ('+10', '+10000'), ('+2', '+4'),
                              ('+1}', '+20}'), ('+10000', '+3'), ('\r\n', '\n')]:
            offset = src.index(before)
            src = src[:offset] + after + src[offset+len(before):]
            result = s.edit(offset, offset+len(before), after)
            self.assertEqual(result, full.compile(src))
            self.assertEqual(result.code, cold(src))

    def test_failure_does_not_replace_pending_line(self):
        src = 'fn f(x:int){x}\nfn main(x:int){f(x)+1}'
        s = Session()
        s.compile(src)
        pos = src.index('+1') + 1
        s.edit(pos, pos+1, '123')
        with patch('incremental.emit', side_effect=ValueError('emit failed')):
            with self.assertRaisesRegex(ValueError, 'emit failed'):
                s.edit(pos, pos+3, '4')
        for invalid in ['@', 'oops', 'main(x)', '1} fn f(x:int){x', '\n@']:
            with self.assertRaises(ValueError) as expected:
                cold(src[:pos] + invalid + '}')
            with self.assertRaises(ValueError) as actual:
                s.edit(pos, pos+3, invalid)
            self.assertEqual(str(actual.exception), str(expected.exception))
        self.assertEqual(s.edit(pos, pos+3, '5').code, cold(src[:pos] + '5}'))
        self.assertEqual(s.compile(src).code, cold(src))

    def test_structural_edit_and_shared_lines(self):
        src = 'fn main(x:int){x+1}'
        s = Session()
        s.compile(src)
        pos = src.index('1')
        changed = '2}fn add(x:int){x+1'
        result = s.edit(pos, pos+1, changed)
        self.assertEqual(result.rebuilt, ('main', 'add'))
        src = src[:pos] + changed + '}'
        self.assertEqual(result.code, cold(src))
        self.assertEqual(s.edit(pos, pos+1, 'add(x)').code,
                         cold(src[:pos] + 'add(x)' + src[pos+1:]))


class MultilineEditTests(unittest.TestCase):
    def test_body_splices_leave_other_functions_alone(self):
        from benchmarks.bench_incremental import long_suffix
        suffix = long_suffix(200)[0].split('\n', 1)[1]
        src = 'fn main(x:int){\r\n    x+1\r\n}\r\n' + suffix
        session, full = Session(), Session()
        session.compile(src)
        full.compile(src)
        with patch.object(session, '_materialize', side_effect=AssertionError), \
             patch.object(session, '_update', side_effect=AssertionError):
            for before, after in [('x+1', 'let y=x+3\r\n    y+2'),
                                  ('y+2', 'y+1000'), ('\r\n    y', '\n\n    y'),
                                  ('let y=x+3\n\n    y+1000', 'x+1'),
                                  ('\r\n    x+1\r\n', 'x+2'), ('x+2', '\nx+3\n')]:
                pos = src.index(before)
                src = src[:pos] + after + src[pos+len(before):]
                result = session.edit(pos, pos + len(before), after)
                self.assertEqual(result, full.compile(src))
                self.assertEqual(result.code, cold(src))
        self.assertFalse(session.compile(src).emitted)

    def test_duplicate_lines_switch_and_rollback(self):
        src = 'fn f(x:int){\n\nx+1\n}\nfn main(x:int){\n\nx+1\n}\nfn g(x:int){\nx+1\n}'
        session, full = Session(), Session()
        session.compile(src)
        full.compile(src)
        for name, before, after in [('main', 'x+1', '\n\nf(x)\n'),
                                    ('main', 'f(x)', 'x+1'),
                                    ('main', '\n\n\n\n', '\n'),
                                    ('g', 'x+1', 'x+12'),
                                    ('main', 'x+1', 'g(x)'),
                                    ('g', 'x+12', 'x+3')]:
            pos = src.index(before, src.index('{', src.index('fn ' + name)))
            with self.assertRaises(ValueError) as expected:
                cold(src[:pos] + '@' + src[pos:])
            with self.assertRaises(ValueError) as actual:
                session.edit(pos, pos, '@')
            self.assertEqual(str(actual.exception), str(expected.exception))
            src = src[:pos] + after + src[pos+len(before):]
            self.assertEqual(session.edit(pos, pos+len(before), after), full.compile(src))
            for key, rows in session._lines.by_text.items():
                self.assertEqual(len(rows), len(full._lines.by_text[key]))
                self.assertEqual(len(rows), len({id(origin) for origin, _ in rows}))

    def test_multiline_shared_boundary(self):
        for src in ['fn f(x:int){x} fn main(x:int){\nx+1\n}',
                    'fn main(x:int){\nx+1\n} fn f(x:int){x}']:
            session = Session()
            session.compile(src)
            pos = src.index('+1') + 1
            result = session.edit(pos, pos+1, '100')
            self.assertEqual(result.code, cold(src.replace('+1', '+100')))
            self.assertIsNone(session._pending)

    def test_large_dominant_function_uses_normal_update(self):
        from benchmarks.bench_incremental import long_suffix
        src = long_suffix(300)[0]
        session = Session()
        session.compile(src)
        pos = src.index('x+299') + 2
        with patch.object(session, '_update', wraps=session._update) as update:
            result = session.edit(pos, pos + 3, '400')
        update.assert_called_once()
        self.assertEqual(result.code, cold(src.replace('x+299', 'x+400')))
        self.assertEqual(result.rebuilt, ('helper',))


class CallerEditTests(unittest.TestCase):
    def test_diamond_and_repeated_caller_reuse(self):
        from benchmarks.bench_incremental import diamond
        src = diamond(300)
        s, full = Session(), Session()
        s.compile(src)
        full.compile(src)
        with patch.object(s, '_update', side_effect=AssertionError), \
             patch.object(s, '_materialize', side_effect=AssertionError), \
             patch.object(s, '_caller_tokens', wraps=s._caller_tokens) as collect:
            for old, new in [('x+1', 'let y=x+10\r\n    y*2'), ('y*2', 'y*3')]:
                pos = src.index(old)
                src = src.replace(old, new, 1)
                result = s.edit(pos, pos+len(old), new)
                self.assertEqual(result.rebuilt, ('leaf', 'a', 'b', 'main'))
                self.assertEqual(result.reused, ('helper',))
                self.assertEqual(result, full.compile(src))
                self.assertEqual(result.code, cold(src))
            self.assertEqual(collect.call_count, 3)

    def test_caller_pipeline_uses_snapshot_offsets(self):
        s = Session()
        src = BASE.replace('\n', '\r\n')
        s.compile(src)
        pos = src.index('> 0') + 2
        with patch.object(s, '_update', side_effect=AssertionError):
            result = s.edit(pos, pos+1, '-100000\r\n')
            self.assertEqual(result.code, cold(src.replace('> 0', '> -100000\r\n')))
            self.assertEqual(result.rebuilt, ('positives', 'total', 'doubled', 'main'))

    def test_shared_caller_line_and_cycle_recovery(self):
        src = 'fn main(x:int){mid(x)} fn mid(x:int){leaf(x)}\nfn leaf(x:int){x+1}'
        s = Session()
        s.compile(src)
        pos = src.index('x+1')
        changed = src[:pos] + 'x+100}'
        self.assertEqual(s.edit(pos, pos+3, 'x+100').code, cold(changed))
        self.assertIsNotNone(s._pending)
        with self.assertRaises(ValueError) as expected:
            cold(src[:pos] + 'mid(x)}')
        with self.assertRaises(ValueError) as actual:
            s.edit(pos, pos+5, 'mid(x)')
        self.assertEqual(str(actual.exception), str(expected.exception))
        self.assertEqual(s.edit(pos, pos+5, 'x+1').code, cold(src))

    def test_unused_caller_and_switch(self):
        src = 'fn a(x:int){b(x)}\nfn b(x:int){x+1}\nfn main(x:int){x}'
        s = Session()
        s.compile(src)
        pos = src.index('+1') + 1
        result = s.edit(pos, pos+1, '200')
        self.assertEqual(result.rebuilt, ('a', 'b'))
        self.assertFalse(result.emitted)
        src = src.replace('+1', '+200')
        self.assertEqual(s.edit(len(src)-2, len(src)-1, 'a(x)').code,
                         cold(src[:-2] + 'a(x)}'))


class SemanticEditTests(unittest.TestCase):
    def test_equivalent_diamond_skips_callers_and_emission(self):
        src = ('fn f(x:int){x*2}\nfn a(x:int){f(x)+1}\n'
               'fn b(x:int){f(x)*3}\nfn main(x:int){a(x)+b(x)}')
        for local in (True, False):
            s = Session()
            original = s.compile(src)
            pos = src.index('x*2')
            current = src
            for expr, cost in [('x+x', 1), ('2*x', 2), ('x*2', 2)]:
                current = current[:pos] + expr + current[pos+3:]
                with patch('incremental.emit', side_effect=AssertionError), \
                     patch('src.frontend.parse_body', side_effect=AssertionError), \
                     patch.object(s, '_caller_tokens', side_effect=AssertionError):
                    result = s.edit(pos, pos+3, expr) if local else s.compile(current)
                self.assertEqual(result.rebuilt, ('f',))
                self.assertEqual(result.reused, ('a', 'b', 'main'))
                self.assertFalse(result.emitted)
                self.assertEqual(result.code, original.code)
                self.assertEqual(result.code, cold(current))
                self.assertEqual(s._records['f'][2], cost)
            changed = s.edit(pos, pos+3, 'x*3')
            self.assertEqual(changed.rebuilt, ('f', 'a', 'b', 'main'))
            self.assertEqual(changed.code, cold(src.replace('x*2', 'x*3')))

    def test_commutation_and_noncommuting_subtraction(self):
        s = Session()
        def run(expr):
            src = 'fn f(x:int,y:int){' + expr + '} fn main(x:int){f(x,3)}'
            result = s.compile(src)
            self.assertEqual(result.code, cold(src))
            return result
        run('x+y')
        self.assertEqual(run('y+x').rebuilt, ('f',))
        run('x-y')
        self.assertEqual(run('y-x').rebuilt, ('f', 'main'))

    def test_new_call_is_recorded_even_when_value_matches(self):
        src = 'fn g(x:int){x+x}\nfn f(x:int){x*2}\nfn main(x:int){f(x)}'
        s = Session()
        s.compile(src)
        edited = src.replace('x*2', 'g(x)')
        self.assertEqual(s.compile(edited).rebuilt, ('f',))
        self.assertEqual(s._records['f'][1], ('g',))
        changed = edited.replace('x+x', 'x+1')
        result = s.compile(changed)
        self.assertEqual(result.rebuilt, ('g', 'f', 'main'))
        self.assertEqual(result.code, cold(changed))

    def test_exclude_io_and_i32_and_signature_changes(self):
        for src in ['fn f(x:int) !io {x*2} fn main(x:int) !io {f(x)}',
                    'fn f(x:i32){x*2} fn main(x:i32){f(x)}']:
            s = Session()
            s.compile(src)
            edited = src.replace('x*2', 'x+x')
            result = s.compile(edited)
            self.assertEqual(result.rebuilt, ('f', 'main'))
            self.assertEqual(result.code, cold(edited))
        s = Session()
        s.compile('fn f(x:int){x*2} fn main(x:int){f(x)}')
        with self.assertRaisesRegex(ValueError, 'requires !io'):
            s.compile('fn f(x:int) !io {x+x} fn main(x:int){f(x)}')


class PolynomialEditTests(unittest.TestCase):
    def test_equivalent_forms_and_near_miss(self):
        pairs = [('(x+1)*(x+1)', 'x*x+2*x+1'),
                 ('(x-3)*(x-3)', 'x*x-6*x+9'),
                 ('(x-1)*(x+1)', 'x*x-1'),
                 ('x*(x*x+3)+1', 'x*x*x+3*x+1'),
                 ('x*x-x*x+x', 'x')]
        for a, b in pairs:
            for local in (True, False):
                s = Session()
                def source(expr):
                    return 'fn f(x:int){' + expr + '}\nfn main(x:int){f(x)+f(x+1)}'
                first = s.compile(source(a))
                pos = source(a).index('{') + 1
                for before, after in [(a, b), (b, a)]:
                    with patch('incremental.emit', side_effect=AssertionError), \
                         patch.object(s, '_caller_tokens', side_effect=AssertionError):
                        result = (s.edit(pos, pos + len(before), after) if local
                                  else s.compile(source(after)))
                    self.assertEqual(result.rebuilt, ('f',))
                    self.assertEqual(result.reused, ('main',))
                    self.assertFalse(result.emitted)
                    self.assertEqual(first.code, cold(source(after)))
                miss = s.compile(source(b + '+1'))
                self.assertEqual(miss.rebuilt, ('f', 'main'))
                self.assertEqual(miss.code, cold(source(b + '+1')))

    def test_polynomial_exactness(self):
        from axiom import compile_fn
        for k in (-46340, -17, 0, 1, 46340):
            expr = f'x*x+({2*k})*x+{k*k}'
            graph = parse_ir('fn f(x:int){' + expr + '} fn main(x:int){f(x)}')
            self.assertEqual(graph.values[-1].kind, '*')
            self.assertEqual(graph.values[-1].inputs[0], graph.values[-1].inputs[1])
            fn = compile_fn(graph.optimize(), 'auto')
            for x in (-(1 << 180), -1, 0, 13, 1 << 180):
                self.assertEqual(fn(x), (x+k)**2)

    def test_compact_form_and_large_coefficients(self):
        from axiom import compile_fn
        for expr, expected in [('(x+2)*(x+3)', lambda x: (x+2)*(x+3)),
                               ('x*2147483647*3', lambda x: x*2147483647*3)]:
            graph = parse_ir('fn f(x:int){' + expr + '} fn main(x:int){f(x)}')
            self.assertTrue(all(-(1<<31) <= v.integer < 1<<31 for v in graph.values))
            fn = compile_fn(graph.optimize(), 'auto')
            self.assertEqual(fn(1 << 100), expected(1 << 100))


class BindingEditTests(unittest.TestCase):
    def test_equivalent_bindings_across_updates(self):
        for ranged in (False, True):
            s = Session()
            prefix = 'fn square(x:int){'
            suffix = '}\nfn main(x:int){square(x)+square(x+1)}'
            old = 'x*x+2*x+1'
            initial = s.compile(prefix + old + suffix)
            for body in ('let y=x+1; y*y', 'let plus=x+1\r\nlet z=plus\r\nz*z',
                         'let unused=x*7; let y=x+1; y*y', '(x+1)*(x+1)'):
                src = prefix + body + suffix
                with patch('incremental.emit', side_effect=AssertionError), \
                     patch.object(s, '_caller_tokens', side_effect=AssertionError):
                    result = (s.edit(len(prefix), len(prefix)+len(old), body)
                              if ranged else s.compile(src))
                self.assertEqual(result.rebuilt, ('square',))
                self.assertEqual(result.reused, ('main',))
                self.assertFalse(result.emitted)
                self.assertEqual(initial.code, cold(src))
                graph = s._records['square'][0]
                self.assertEqual(graph.names, (('x', 0),))
                old = body
            changed = s.compile(prefix + 'let y=x+2; y*y' + suffix)
            self.assertEqual(changed.rebuilt, ('square', 'main'))
            self.assertTrue(changed.emitted)

    def test_invalid_unused_binding_and_recovery(self):
        s = Session()
        src = 'fn f(x:int){x}\nfn main(x:int){f(x)}'
        s.compile(src)
        pos = src.index('{') + 1
        for bad in ('let unused=missing; ', 'let x=0; ', 'let y=x; let y=1; '):
            with self.assertRaises(ValueError) as expected:
                cold(src[:pos]+bad+src[pos:])
            with self.assertRaises(ValueError) as actual:
                s.edit(pos, pos, bad)
            self.assertEqual(str(actual.exception), str(expected.exception))
        result = s.edit(pos, pos, 'let unused=x*3; ')
        self.assertFalse(result.emitted)
        self.assertEqual(s._records['f'][2], 2)

    def test_preserve_trace_and_dependency(self):
        s = Session()
        src = 'fn f(a:[i32]) !io {a.sum()} fn main(a:[i32]) !io {f(a)}'
        s.compile(src)
        edited = src.replace('a.sum()', 'let unused=a.trace(); a.sum()')
        result = s.compile(edited)
        self.assertEqual(result.rebuilt, ('f', 'main'))
        self.assertEqual(result.code, cold(edited))
        self.assertEqual(sum(v.kind == 'trace' for v in parse_ir(edited).values), 1)
        src = 'fn g(x:int){x+1}\nfn f(x:int){x}\nfn main(x:int){f(x)}'
        s.compile(src)
        result = s.compile(src.replace('{x}', '{let unused=g(x); x}'))
        self.assertEqual(result.rebuilt, ('f',))
        self.assertEqual(s._records['f'][1], ('g',))

    def test_degree_limit_keeps_original_graph_and_bindings(self):
        from axiom import compile_fn
        src = ('fn f(x:int){let a=x*x; let b=a*a; let c=b*b; let d=c*c; '
               'let e=d*d; e*e} fn main(x:int){f(x)}')
        s = Session()
        s.compile(src)
        graph = s._records['f'][0]
        self.assertIn('e', dict(graph.names))
        self.assertEqual(compile_fn(parse_ir(src).optimize(), 'auto')(7), 7**64)


class MultivariateEditTests(unittest.TestCase):
    def test_two_variable_squares_and_near_misses(self):
        prefix = 'fn f(x:int,y:int){'
        suffix = '}\nfn main(n:int){f(n,3)+f(4,n)}'
        for local in (True, False):
            s = Session()
            old = '(x+y)*(x+y)'
            s.compile(prefix + old + suffix)
            for expr, same in [('x*x+2*x*y+y*y', True),
                               ('let z=y+x; z*z', True),
                               ('x*x-2*x*y+y*y', False),
                               ('(y-x)*(y-x)', True),
                               ('x*x-3*x*y+y*y', False)]:
                src = prefix + expr + suffix
                result = (s.edit(len(prefix), len(prefix)+len(old), expr)
                          if local else s.compile(src))
                self.assertEqual(result.rebuilt, ('f',) if same else ('f', 'main'))
                self.assertEqual(result.emitted, not same)
                self.assertEqual(result.code, cold(src))
                old = expr

    def test_three_inputs_and_distributivity(self):
        from axiom import compile_fn
        prefix = 'fn f(x:int,y:int,z:int){'
        suffix = '} fn main(n:int){f(n,5,7)}'
        for a, b, expected in [
                ('let t=x+y-z; t*t', 'x*x+y*y+z*z+2*x*y-2*x*z-2*y*z', lambda n: (n-2)**2),
                ('x*(y+z)', 'z*x+y*x', lambda n: n*12),
                ('x*y-y*x+z', 'z', lambda n: 7)]:
            s = Session()
            s.compile(prefix+a+suffix)
            src = prefix+b+suffix
            self.assertEqual(s.compile(src).rebuilt, ('f',))
            fn = compile_fn(parse_ir(src).optimize(), 'auto')
            for n in (0, -1, 2**180, -(2**180)):
                self.assertEqual(fn(n), expected(n))

    def test_preserve_compact_forms_and_limits(self):
        from axiom import compile_fn
        for expr, expected in [('let a=x+y; let b=a*a; b*b*b', lambda x: (x+3)**6),
                               ('let a=x+y; a*2147483647*3', lambda x: (x+3)*2147483647*3),
                               ('let a=x+y; (a+1)*(a+2)', lambda x: (x+4)*(x+5))]:
            src = 'fn f(x:int,y:int){'+expr+'} fn main(n:int){f(n,3)}'
            s = Session()
            s.compile(src)
            self.assertIn('a', dict(s._records['f'][0].names))
            self.assertEqual(compile_fn(parse_ir(src).optimize(), 'auto')(100), expected(100))


class CrossFunctionEditTests(unittest.TestCase):
    def test_add_and_remove_edge_then_change_callee(self):
        prefix = 'fn square(x:int){x*x}\nfn f(x:int,y:int){'
        suffix = '}\nfn main(x:int){f(x,3)}'
        direct, call = 'x*x+2*x*y+y*y', 'square(x+y)'
        for local in (False, True):
            for old, new in [(direct, call), (call, direct)]:
                s = Session()
                initial = s.compile(prefix+old+suffix)
                src = prefix+new+suffix
                with patch('incremental.emit', side_effect=AssertionError), \
                     patch.object(s, '_caller_tokens', side_effect=AssertionError):
                    result = (s.edit(len(prefix), len(prefix)+len(old), new)
                              if local else s.compile(src))
                self.assertEqual(result.rebuilt, ('f',))
                self.assertEqual(initial.code, cold(src))
                self.assertEqual(s._records['f'][1], ('square',) if new == call else ())
                pos = src.index('x*x')
                result = s.edit(pos, pos+3, 'x*x+1')
                expected = ('square', 'f', 'main') if new == call else ('square',)
                self.assertEqual(result.rebuilt, expected)
                self.assertEqual(result.emitted, new == call)
                self.assertEqual(result.code, cold(src.replace('x*x', 'x*x+1', 1)))

    def test_distributed_calls_and_repeated_edges(self):
        prefix = 'fn sq(a:int){a*a}\nfn f(x:int,y:int){'
        suffix = '}\nfn main(n:int){f(n,5)}'
        s = Session()
        s.compile(prefix+'sq(x+y)'+suffix)
        src = prefix+'sq(x)+2*x*y+sq(y)'+suffix
        result = s.compile(src)
        self.assertEqual(result.rebuilt, ('f',))
        self.assertEqual(result.code, cold(src))
        self.assertEqual(s._records['f'][1], ('sq',))
        fresh = Session()
        fresh.compile(src)
        self.assertEqual(s._records['f'], fresh._records['f'])

    def test_equal_graph_cannot_hide_cycle_or_io(self):
        prefix = ('fn log(x:int) !io {x}\nfn g(x:int){f(x)}\nfn f(x:int){')
        suffix = '}\nfn main(x:int){g(x)}'
        s = Session()
        first = s.compile(prefix+'x'+suffix)
        for body in ('g(x)', 'f(x)', 'log(x)', 'missing(x)', 'g(x,x)'):
            with self.assertRaises(ValueError) as expected:
                cold(prefix+body+suffix)
            with self.assertRaises(ValueError) as actual:
                s.edit(len(prefix), len(prefix)+1, body)
            self.assertEqual(str(actual.exception), str(expected.exception))
        self.assertEqual(s.edit(len(prefix), len(prefix)+1, 'x+0').code, first.code)


class PropagationTests(unittest.TestCase):
    def test_stop_mid_chain_and_keep_new_expansion_cost(self):
        src = ('fn main(n:int){outer(n)}\nfn outer(n:int){diff(n)*3}\n'
               'fn diff(x:int){shift(x+1)-shift(x)}\nfn shift(x:int){x+1}')
        for local in (False, True):
            s = Session()
            initial = s.compile(src)
            old_cost = s._records['diff'][2]
            pos = src.rindex('x+1')
            edited = src[:pos] + 'x}'
            with patch('incremental.emit', side_effect=AssertionError), \
                 patch.object(s, '_caller_tokens', wraps=s._caller_tokens) as collect:
                result = s.edit(pos, pos+3, 'x') if local else s.compile(edited)
            self.assertEqual(result.rebuilt, ('diff', 'shift'))
            self.assertEqual(result.reused, ('main', 'outer'))
            self.assertFalse(result.emitted)
            self.assertEqual(initial.code, cold(edited))
            self.assertNotEqual(old_cost, s._records['diff'][2])
            if local:
                self.assertEqual([c.args[0].name for c in collect.call_args_list], ['diff'])
            fresh = Session()
            fresh.compile(edited)
            self.assertEqual(s._records, fresh._records)
            result = s.edit(pos, pos+1, 'x*2')
            self.assertEqual(result.rebuilt, ('main', 'outer', 'diff', 'shift'))
            self.assertEqual(result.code, cold(src[:pos] + 'x*2}'))

    def test_diamond_one_path_survives(self):
        src = ('fn shift(x:int){x+1}\nfn stable(x:int){shift(x)-x-shift(0)}\n'
               'fn outer(x:int){stable(x)+2}\nfn live(x:int){shift(x)*2}\n'
               'fn main(x:int){outer(x)+live(x)}')
        for local in (True, False):
            s = Session()
            s.compile(src)
            pos = src.index('1')
            edited = src.replace('1', '100')
            result = s.edit(pos, pos+1, '100') if local else s.compile(edited)
            self.assertEqual(result.rebuilt, ('shift', 'stable', 'live', 'main'))
            self.assertEqual(result.reused, ('outer',))
            self.assertEqual(result.code, cold(edited))
            self.assertTrue(result.emitted)

    def test_two_changed_paths_cancel_at_join(self):
        src = ('fn shift(x:int){x+1}\nfn a(x:int){shift(x)+5}\n'
               'fn b(x:int){shift(x)-3}\nfn join(x:int){a(x)-b(x)}\n'
               'fn main(x:int){join(x)}')
        s = Session()
        s.compile(src)
        edited = src.replace('x+1', 'x+42')
        result = s.compile(edited)
        self.assertEqual(result.rebuilt, ('shift', 'a', 'b', 'join'))
        self.assertEqual(result.reused, ('main',))
        self.assertEqual(result.code, cold(edited))
        self.assertFalse(result.emitted)

    def test_unchecked_child_forces_rebuild(self):
        src = ('fn f(x:int){x+1}\nfn long(x:int){f(x)' + '+1'*35 +
               '}\nfn other(x:int){f(x)+1}\nfn both(x:int){long(x)+other(x)}\n'
               'fn main(x:int){both(x)}')
        s = Session()
        s.compile(src)
        edited = src.replace('x+1', 'x+2')
        result = s.compile(edited)
        self.assertEqual(result.reused, ())
        self.assertEqual(result.code, cold(edited))


class BatchEditTests(unittest.TestCase):
    src = ('fn main(x:int){gap(x)*3}\nfn gap(x:int){a(x)-b(x)}\n'
           'fn a(x:int){x+5}\nfn b(x:int){x+2}')

    def edits(self, a='105', b='102'):
        return [dict(start=self.src.index('+'+n)+1, end=self.src.index('+'+n)+2, text=t)
                for n, t in [('2', b), ('5', a)]]

    def test_offset_changes_cancel_at_join(self):
        s = Session()
        first = s.compile(self.src)
        after = self.src.replace('+5', '+105').replace('+2', '+102')
        with patch('incremental.emit', side_effect=AssertionError):
            result = s.edit_many(self.edits())
        self.assertEqual(result.rebuilt, ('gap', 'a', 'b'))
        self.assertEqual(result.reused, ('main',))
        self.assertFalse(result.emitted)
        self.assertEqual(result.code, first.code)
        self.assertEqual(result.code, cold(after))
        self.assertEqual(s._materialize(), after)
        result = s.compile(self.src.replace('+2', '+3'))
        self.assertTrue(result.emitted)
        self.assertEqual(result.code, cold(self.src.replace('+2', '+3')))

    def test_edited_parent_and_new_forward_dependency(self):
        s = Session()
        original = 'fn main(x:int){b(x)+a(x)}\nfn b(x:int){x+2}\nfn a(x:int){x+1}'
        s.compile(original)
        changed = original.replace('x+2', 'a(x)+1').replace('x+1', 'x+10')
        result = s.compile(changed)
        self.assertEqual(result.code, cold(changed))
        self.assertEqual(result.rebuilt, ('main', 'b', 'a'))
        fresh = Session()
        fresh.compile(changed)
        self.assertEqual(s._records, fresh._records)
        balanced = changed.replace('x+10', 'x+11').replace('a(x)+1', 'a(x)+0')
        self.assertEqual(s.compile(balanced).code, cold(balanced))

    def test_both_edits_required_and_failure_is_atomic(self):
        s = Session()
        s.compile(self.src)
        bad = self.edits(b='missing')
        for edits in [bad, [], None, [{}], self.edits()*2,
                      [dict(start=False, end=1, text='')],
                      [dict(start=0, end=3, text=''), dict(start=2, end=2, text='a')]]:
            with self.assertRaises(ValueError):
                s.edit_many(edits)
            self.assertEqual(s._materialize(), self.src)
        self.assertFalse(s.edit_many(self.edits()).emitted)

    def test_batch_after_pending_edit_and_cycle_recovery(self):
        s = Session()
        s.compile(self.src)
        pos = self.src.index('+5')+1
        s.edit(pos, pos+1, '100')
        current = self.src.replace('+5', '+100')
        def swap(a, b):
            return [dict(start=current.index(v), end=current.index(v)+len(v), text=t)
                    for v, t in [('x+100', a), ('x+2', b)]]
        with self.assertRaisesRegex(ValueError, 'recursive call'):
            s.edit_many(swap('b(x)', 'a(x)'))
        self.assertEqual(s._materialize(), current)
        self.assertEqual(s.edit_many(swap('x+5', 'x+2')).code, cold(self.src))

    def test_json_batch(self):
        messages = [dict(source=self.src), dict(source=self.src, edits=self.edits()),
                    dict(edits=self.edits(), code=False)]
        out = subprocess.check_output([sys.executable, ROOT/'incremental.py'], text=True,
                                      input=''.join(json.dumps(m)+'\n' for m in messages))
        first, bad, final = map(json.loads, out.splitlines())
        self.assertTrue(first['ok'])
        self.assertFalse(bad['ok'])
        self.assertEqual(final['reused'], ['main'])
        self.assertNotIn('code', final)


class ConditionalEditTests(unittest.TestCase):
    def test_abs_and_adjacent_cut(self):
        from axiom import compile_fn
        prefix = 'fn abs(x:int){'
        suffix = '}\nfn main(n:int){abs(n)}'
        for ranged in (True, False):
            old = 'if x<0 {0-x} else {x}'
            s = Session()
            first = s.compile(prefix+old+suffix)
            for expr in ('if x>=0 {x} else {0-x}', 'if x<=-1 {0-x} else {x}',
                         'if x> -1 {x} else {0-x}'):
                src = prefix+expr+suffix
                with patch('incremental.emit', side_effect=AssertionError):
                    r = (s.edit(len(prefix), len(prefix)+len(old), expr)
                         if ranged else s.compile(src))
                self.assertEqual(r.rebuilt, ('abs',))
                self.assertFalse(r.emitted)
                self.assertEqual(first.code, cold(src))
                fn = compile_fn(parse_ir(src).optimize(), 'auto')
                for x in (-(2**180), -1, 0, 1, 2**180):
                    self.assertEqual(fn(x), abs(x))
                old = expr

    def test_slot_remapping_and_nested_branches(self):
        from axiom import compile_fn
        prefix = 'fn pick(a:int,b:int,c:int,d:int){'
        suffix = '} fn main(x:int){pick(x,3,7,11)}'
        left = 'if a<b {if c!=a {c-d} else {a}} else {d+b}'
        right = 'if b<=a {d+b} else {if a==c {a} else {c-d}}'
        s = Session()
        first = s.compile(prefix+left+suffix)
        src = prefix+right+suffix
        self.assertEqual(s.compile(src).reused, ('main',))
        self.assertEqual(first.code, cold(src))
        fn = compile_fn(parse_ir(src).optimize(), 'auto')
        for x in (-10, 2, 3, 4, 7):
            self.assertEqual(fn(x), -4 if x < 3 else 14)

    def test_boundary_mismatch_and_extremes(self):
        from axiom import compile_fn
        s = Session()
        for k in (-2147483648, 0, 2147483647):
            def source(op, a, b):
                return (f'fn f(x:int){{if x {op} {k} {{{a}}} else {{{b}}}}}'
                        ' fn main(n:int){f(n)}')
            s.compile(source('<=', 1, 2))
            result = s.compile(source('>', 2, 1))
            self.assertFalse(result.emitted)
            src = source('>=', 2, 1)
            self.assertEqual(s.compile(src).rebuilt, ('f', 'main'))
            fn = compile_fn(parse_ir(src).optimize(), 'auto')
            self.assertEqual([fn(x) for x in (k-1, k, k+1)], [1, 2, 2])

    def test_io_not_reused_and_bad_branch_diagnosed(self):
        s = Session()
        src = 'fn f(x:int) !io {if x<0 {1} else {2}} fn main(n:int) !io {f(n)}'
        s.compile(src)
        edited = src.replace('x<0 {1} else {2}', 'x>=0 {2} else {1}')
        self.assertEqual(s.compile(edited).rebuilt, ('f', 'main'))
        bad = src.replace('{1}', '{missing}')
        with self.assertRaises(ValueError) as expected:
            cold(bad)
        with self.assertRaises(ValueError) as actual:
            s.compile(bad)
        self.assertEqual(str(actual.exception), str(expected.exception))


class UnreachableEditTests(unittest.TestCase):
    def test_dead_edit_and_removal(self):
        prefix = 'fn pick(x:int){'
        suffix = '} fn main(n:int){pick(n)}'
        expr = 'if x>10 {if x>5 {100} else {200}} else {0}'
        s = Session()
        first = s.compile(prefix+expr+suffix)
        for new in (expr.replace('200', '300'), 'if x>10 {100} else {0}'):
            with patch('incremental.emit', side_effect=AssertionError):
                result = s.edit(len(prefix), len(prefix)+len(expr), new)
            self.assertEqual(result.rebuilt, ('pick',))
            self.assertFalse(result.emitted)
            self.assertEqual(first.code, cold(prefix+new+suffix))
            expr = new

    def test_order_exclusions_and_slot_compaction(self):
        prefix = 'fn f(a:int,b:int,c:int,d:int){'
        suffix = '} fn main(x:int){f(1,x,3,4)}'
        for old, new in [
            ('if b<c {if c<=b {a} else {d-b}} else {c}', 'if b<c {d-b} else {c}'),
            ('if b!=3 {if b==3 {a} else {b}} else {c}', 'if b!=3 {b} else {c}'),
            ('if b<c {if c<d {if b>=d {a} else {d}} else {c}} else {b}',
             'if b<c {if c<d {d} else {c}} else {b}'),
            ('if b==b {b} else {a}', 'b'),
            ('if b!=b {a} else {42}', '42'),
            ('if b<c {d-b} else {d-b}', 'd-b'),
        ]:
            with self.subTest(old=old):
                s = Session()
                first = s.compile(prefix+old+suffix)
                src = prefix+new+suffix
                self.assertEqual(s.compile(src).reused, ('main',))
                self.assertEqual(first.code, cold(src))

    def test_live_boundary_and_unbounded_input(self):
        from axiom import compile_fn
        for k in (-2147483648, 10, 2147483647):
            src = (f'fn f(x:int){{if x>={k} {{if x>{k} {{1}} else {{2}}}} else {{0}}}}'
                   ' fn main(n:int){f(n)}')
            s = Session()
            s.compile(src.replace('{2}', '{3}'))
            result = s.compile(src)
            self.assertEqual(result.rebuilt, ('f', 'main'))
            self.assertEqual(result.code, cold(src))
            fn = compile_fn(parse_ir(src).optimize(), 'auto')
            self.assertEqual([fn(n) for n in (-2**180, k-1, k, k+1, 2**180)],
                             [0, 0, 2, 1, 1])

    def test_dead_branch_still_checked(self):
        src = 'fn f(x:int){if x<0 {if x>=0 {99} else {x}} else {0}} fn main(n:int){f(n)}'
        s = Session()
        s.compile(src)
        i = src.index('99')
        for bad in ('missing', '2147483648', 'x+'):
            with self.assertRaises(ValueError) as expected:
                cold(src.replace('99', bad))
            with self.assertRaises(ValueError) as actual:
                s.edit(i, i+2, bad)
            self.assertEqual(str(actual.exception), str(expected.exception))
        self.assertFalse(s.edit(i, i+2, '88').emitted)


class CallerRangeTests(unittest.TestCase):
    prefix = ('fn pick(x:int){if x<0 {200} else {x}}\n'
              'fn abs(x:int){if x<0 {0-x} else {x}}\n'
              'fn safe(n:int){pick(abs(n))}\n')

    def test_prune_at_call_then_change_argument_range(self):
        src = self.prefix + 'fn main(n:int){safe(n)}'
        for local in (False, True):
            s = Session()
            first = s.compile(src)
            pos = src.index('200')
            edited = src.replace('200', '300')
            with patch('incremental.emit', side_effect=AssertionError):
                result = s.edit(pos, pos+3, '300') if local else s.compile(edited)
            self.assertEqual(result.rebuilt, ('pick', 'safe'))
            self.assertEqual(result.reused, ('abs', 'main'))
            self.assertEqual(first.code, cold(edited))
            fresh = Session()
            fresh.compile(edited)
            self.assertEqual(s._records, fresh._records)
            changed = edited.replace('0-x', 'x')
            result = s.compile(changed)
            self.assertEqual(result.rebuilt, ('abs', 'safe', 'main'))
            self.assertEqual(result.code, cold(changed))
            from axiom import compile_fn
            self.assertEqual(compile_fn(parse_ir(changed), 'auto')(-1), 300)

    def test_facts_isolated_per_caller(self):
        from axiom import compile_fn
        for expr in ('safe(n)+live(n)', 'live(n)+safe(n)'):
            src = self.prefix + 'fn live(n:int){pick(n)}\nfn main(n:int){' + expr + '}'
            s = Session()
            s.compile(src)
            edited = src.replace('200', '300')
            result = s.compile(edited)
            self.assertIn('main', result.rebuilt)
            self.assertEqual(result.code, cold(edited))
            fn = compile_fn(parse_ir(edited), 'auto')
            for x in (-2**180, -1, 0, 1, 2**180):
                self.assertEqual(fn(x), abs(x)+(300 if x<0 else x))

    def test_alias_arithmetic_and_partial_branch(self):
        for body, call in [
            ('if x<y {200} else {x+1}', 'f(n,n)'),
            ('if x<=0 {200} else {x-y}', 'f(abs(n)*2+1,n)'),
            ('if x<0 {200} else {if y<0 {y} else {x}}', 'f(abs(n),n)'),
            ('if x<y {200} else {42}', 'f(abs(n),-1)'),
        ]:
            src = ('fn f(x:int,y:int){'+body+'}\nfn abs(x:int){if x<0 {0-x} else {x}}\n'
                   'fn g(n:int){'+call+'+'+call+'}\nfn main(n:int){g(n)}')
            with self.subTest(call=call):
                s = Session()
                first = s.compile(src)
                edited = src.replace('200', '300')
                result = s.compile(edited)
                self.assertFalse(result.emitted)
                self.assertEqual(first.code, cold(edited))
                self.assertIn('main', result.reused)

    def test_guard_on_return_and_live_zero(self):
        for op, live in [('<', False), ('<=', True)]:
            src = ('fn abs(x:int){if x<0 {0-x} else {x}}\n'
                   'fn g(n:int){let m=abs(n); if m'+op+'0 {200} else {m}}\n'
                   'fn main(n:int){g(n)}')
            s = Session()
            s.compile(src)
            edited = src.replace('200', '300')
            result = s.compile(edited)
            self.assertEqual('main' in result.rebuilt, live)
            self.assertEqual(result.code, cold(edited))


class OffsetEditTests(unittest.TestCase):
    def test_call_specific_shift_then_reversal(self):
        from axiom import compile_fn
        src = ('fn pick(x:int,y:int){if y>x {y} else {200}}\n'
               'fn next_value(n:int){pick(n,n+1)}\nfn main(n:int){next_value(n)}')
        s = Session()
        first = s.compile(src)
        pos = src.index('200')
        edited = src.replace('200', '300')
        with patch('incremental.emit', side_effect=AssertionError):
            result = s.edit(pos, pos+3, '300')
        self.assertEqual(result.rebuilt, ('pick', 'next_value'))
        self.assertEqual(result.reused, ('main',))
        self.assertEqual(first.code, cold(edited))
        for arg in ('n-1', 'n', '1-n'):
            changed = edited.replace('n+1', arg)
            result = s.compile(changed)
            # Both n-1 and n select the same constant fallback.
            self.assertEqual('main' in result.rebuilt, arg != 'n')
            self.assertEqual(result.code, cold(changed))
            fn = compile_fn(parse_ir(changed), 'auto')
            for n in (-2**180, 0, 2**180):
                self.assertEqual(fn(n), 1-n if arg == '1-n' and n <= 0 else 300)

    def test_local_bindings_and_opposite_shifts(self):
        prefix = ('fn f(x:int){let a=x+4; let b=a-3; if b>x {b} else {200}}\n'
                  'fn main(n:int){f(n)}')
        s = Session()
        s.compile(prefix)
        result = s.compile(prefix.replace('200', '300'))
        self.assertEqual(result.reused, ('main',))
        self.assertFalse(result.emitted)
        src = ('fn pick(x:int,y:int){if y>x {y} else {200}}\n'
               'fn g(n:int){pick(n,n+1)+pick(n,n-1)}\nfn main(n:int){g(n)}')
        s.compile(src)
        edited = src.replace('200', '300')
        result = s.compile(edited)
        self.assertIn('main', result.rebuilt)
        self.assertEqual(result.code, cold(edited))


class AffineEditTests(unittest.TestCase):
    def test_equal_then_different_slopes(self):
        from axiom import compile_fn
        src = ('fn pick(x:int,y:int){if y>x {y} else {200}}\n'
               'fn next_value(n:int){pick(2*n+3,n+n+5)}\nfn main(n:int){next_value(n)}')
        for local in (False, True):
            s = Session()
            first = s.compile(src)
            pos = src.index('200')
            edited = src.replace('200', '300')
            with patch('incremental.emit', side_effect=AssertionError):
                result = s.edit(pos, pos+3, '300') if local else s.compile(edited)
            self.assertEqual(result.reused, ('main',))
            self.assertEqual(first.code, cold(edited))
            changed = edited.replace('2*n', '3*n')
            result = s.compile(changed)
            self.assertIn('main', result.rebuilt)
            self.assertEqual(result.code, cold(changed))
            fn = compile_fn(parse_ir(changed), 'auto')
            for x in (-2**300, 1, 2, 3, 2**300):
                self.assertEqual(fn(x), x+x+5 if x < 2 else 300)


class PolynomialComparisonEditTests(unittest.TestCase):
    def test_square_and_near_miss(self):
        from axiom import compile_fn
        src = ('fn pick(x:int,y:int){if y>x {y} else {200}}\n'
               'fn f(n:int){pick(n*n+2*n,(n+1)*(n+1))}\nfn main(n:int){f(n)}')
        for local in (False, True):
            s = Session()
            first = s.compile(src)
            pos = src.index('200')
            edited = src.replace('200', '300')
            with patch('incremental.emit', side_effect=AssertionError):
                result = s.edit(pos, pos+3, '300') if local else s.compile(edited)
            self.assertEqual(result.rebuilt, ('pick', 'f'))
            self.assertEqual(result.reused, ('main',))
            self.assertEqual(first.code, cold(edited))
            changed = edited.replace('2*n', '3*n')
            result = s.compile(changed)
            self.assertIn('main', result.rebuilt)
            self.assertEqual(result.code, cold(changed))
            fn = compile_fn(parse_ir(changed), 'auto')
            for n in (-2**300, -1, 0, 1, 2**300):
                self.assertEqual(fn(n), (n+1)**2 if n < 1 else 300)


class SquareSignEditTests(unittest.TestCase):
    def test_positive_difference_then_zero(self):
        from axiom import compile_fn
        src = ('fn pick(x:int,y:int){if y>x {y} else {200}}\n'
               'fn f(n:int){pick(n,n+n*n+1)}\nfn main(n:int){f(n)}')
        for local in (False, True):
            s = Session()
            first = s.compile(src)
            pos = src.index('200')
            edited = src.replace('200', '300')
            with patch('incremental.emit', side_effect=AssertionError):
                result = s.edit(pos, pos+3, '300') if local else s.compile(edited)
            self.assertEqual(result.rebuilt, ('pick', 'f'))
            self.assertEqual(result.reused, ('main',))
            self.assertEqual(first.code, cold(edited))
            changed = edited.replace('n+n*n+1', 'n+n*n')
            result = s.compile(changed)
            self.assertIn('main', result.rebuilt)
            self.assertEqual(result.code, cold(changed))
            fn = compile_fn(parse_ir(changed), 'auto')
            for n in (-2**300, -1, 0, 1, 2**300):
                self.assertEqual(fn(n), n+n*n if n else 300)


class VertexEditTests(unittest.TestCase):
    def test_vertex_becomes_reachable(self):
        from axiom import compile_fn
        src = ('fn pick(x:int,y:int){if y>x {y} else {200}}\n'
               'fn f(n:int){pick(6*n,n*n+10)}\nfn main(n:int){f(n)}')
        for local in (False, True):
            s = Session()
            first = s.compile(src)
            edited = src.replace('200', '300')
            pos = src.index('200')
            with patch('incremental.emit', side_effect=AssertionError):
                result = s.edit(pos, pos+3, '300') if local else s.compile(edited)
            self.assertEqual(result.rebuilt, ('pick', 'f'))
            self.assertEqual(result.reused, ('main',))
            self.assertEqual(first.code, cold(edited))
            changed = edited.replace('+10', '+9')
            result = s.compile(changed)
            self.assertIn('main', result.rebuilt)
            self.assertEqual(result.code, cold(changed))
            fn = compile_fn(parse_ir(changed), 'auto')
            for n in (-2**180, 2, 3, 4, 2**180):
                self.assertEqual(fn(n), 300 if n == 3 else n*n+9)


class CoupledQuadraticEditTests(unittest.TestCase):
    def test_reachability_on_diagonal(self):
        from axiom import compile_fn
        src = ('fn pick(a:int,b:int){if b>a {b} else {200}}\n'
               'fn f(x:int,y:int){pick(2*x*y,x*x+y*y+1)}\n'
               'fn main(x:int,y:int){f(x,y)}')
        for local in (False, True):
            s = Session()
            first = s.compile(src)
            edited = src.replace('200', '300')
            pos = src.index('200')
            with patch('incremental.emit', side_effect=AssertionError):
                result = s.edit(pos, pos+3, '300') if local else s.compile(edited)
            self.assertEqual(result.rebuilt, ('pick', 'f'))
            self.assertEqual(result.reused, ('main',))
            self.assertEqual(first.code, cold(edited))
            changed = edited.replace('+1', '')
            result = s.compile(changed)
            self.assertIn('main', result.rebuilt)
            self.assertEqual(result.code, cold(changed))
            fn = compile_fn(parse_ir(changed), 'auto')
            for x in (-2**200, -1, 0, 1, 2**200):
                for y in (x, x-1, x+1):
                    self.assertEqual(fn((x, y)), 300 if x == y else x*x+y*y)


class MultivariateSquareEditTests(unittest.TestCase):
    def test_diagonal_after_constant_removed(self):
        from axiom import compile_fn
        src = ('fn pick(a:int,b:int){if b>a {b} else {200}}\n'
               'fn f(x:int,y:int,z:int){pick(x*y+y*z+z*x,x*x+y*y+z*z+1)}\n'
               'fn main(x:int,y:int,z:int){f(x,y,z)}')
        for local in (False, True):
            s = Session()
            first = s.compile(src)
            edited = src.replace('200', '300')
            pos = src.index('200')
            with patch('incremental.emit', side_effect=AssertionError):
                result = s.edit(pos, pos+3, '300') if local else s.compile(edited)
            self.assertEqual(result.rebuilt, ('pick', 'f'))
            self.assertEqual(result.reused, ('main',))
            self.assertEqual(first.code, cold(edited))
            changed = edited.replace('+1', '')
            result = s.compile(changed)
            self.assertIn('main', result.rebuilt)
            self.assertEqual(result.code, cold(changed))
            fn = compile_fn(parse_ir(changed), 'auto')
            for x in (-2**200, -1, 0, 1, 2**200):
                self.assertEqual(fn((x, x, x)), 300)
                self.assertEqual(fn((x, x+1, x)), 2*x*x+(x+1)**2)


class CallerEqualityEditTests(unittest.TestCase):
    def test_change_guard_after_helper_edit(self):
        from axiom import compile_fn
        src = ('fn score(a:int,b:int){if a==b {a+b} else {a*b}}\n'
               'fn main(x:int,y:int){let t=score(x,y); if x==y {t} else {0}}')
        s = Session()
        first = s.compile(src)
        pos = src.index('a*b')
        updated = src.replace('a*b', 'a-b')
        self.assertEqual(s.edit(pos, pos+3, 'a-b').code, first.code)
        changed = updated.replace('x==y', 'x!=y')
        self.assertEqual(s.compile(changed).code, cold(changed))
        self.assertEqual(compile_fn(parse_ir(changed), 'auto')((7, 4)), 3)
