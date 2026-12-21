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
