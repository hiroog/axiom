import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from axiom import emit
from src.frontend import parse_ir, seed_signatures
from src.lexer import tokenize
from src.signatures import signatures

ROOT = Path(__file__).resolve().parents[1]


class SignatureTests(unittest.TestCase):
    def test_header_fragment(self):
        source = 'fn double(x: i32)'
        sig = signatures(source, allow_fragment=True)['double']
        self.assertEqual((sig.name, sig.argument, sig.input), ('double', 'x', 'i32'))
        self.assertIsNone(sig.result)
        self.assertIsNone(sig.body_start)
        self.assertIsNone(sig.body_end)
        with self.assertRaisesRegex(ValueError, '1:18:'):
            parse_ir(source)

    def test_full_corpus_matches_seed(self):
        for path in ROOT.glob('*/*.ax'):
            with self.subTest(path=path.name):
                source = path.read_bytes().decode()
                self.assertEqual(signatures(source), seed_signatures(source))
                old = parse_ir(source, bootstrap=True)
                new = parse_ir(source)
                self.assertEqual(old, new)
                self.assertEqual(emit(old.optimize(), 'auto', 1024),
                                 emit(new.optimize(), 'auto', 1024))

    def test_normal_path_does_not_require_header_regex(self):
        with patch('src.frontend.HEADER', None), patch('src.frontend.BRACE', None):
            graph = parse_ir('fn main(n:i32){f(n)} fn f(n:i32){if n<0 {0} else {n}}')
            self.assertTrue(graph.scalar)

    def test_arrays_effects_and_positions(self):
        source = ('\r\n  fn main(xs: [ i32 ]) -> [ int ] !io {\r\n  xs.trace().map(x=>x+1)\n}'
                  '\rfn test(c:i32){if c==\'}\' {\'{\'} else { 0 }}')
        a, b = signatures(source).values()
        self.assertEqual((a.input, a.result, a.io, a.line, a.column),
                         ('[i32]', '[int]', True, 2, 3))
        self.assertEqual((b.line, b.column, b.io), (5, 1, False))
        self.assertEqual(source[a.body_start:a.body_end], 'xs.trace().map(x=>x+1)\n')
        self.assertEqual(source[b.body_start:b.body_end], "if c=='}' {'{'} else { 0 }")
        self.assertEqual(signatures(source), seed_signatures(source))

    def test_header_stream_ignores_nested_tokens(self):
        src = "fn f(c:i32){ if c=='}' { '{' } else { '\\'' } } fn g(n:i32){n}"
        self.assertEqual([t.text for t in tokenize(src, headers_only=True)],
                         'fn f ( c : i32 ) { } fn g ( n : i32 ) { }'.split())
        self.assertEqual(list(signatures(src)), ['f', 'g'])

    def test_header_reader_preserves_lexical_errors(self):
        for bad in ('@', '/', 'é', '"', "'bad'", '€'):
            source = "fn f(c:i32){if c=='🙂' { 1 }\r\nelse { " + bad + ' } }'
            with self.assertRaises(ValueError) as full:
                list(tokenize(source))
            with self.assertRaises(ValueError) as partial:
                signatures(source)
            self.assertEqual(str(full.exception), str(partial.exception))

    def test_error_locations(self):
        for src, expected in [
            ('', '1:1:'),
            ('fn double(x i32)', "1:13: expected ':', got 'i32'"),
            ('fn f(x:[int){x}', "1:12: expected ']'"),
            ('fn f(x:\r\n  float){x}', '2:3: expected i32 or int or str'),
            ('fn f(x:i32)->str{x}', '1:14: expected i32 or int'),
            ('fn f(x:i32) ! io {x}', '1:15: expected io'),
            ('fn f(x:i32) {\r\n', '2:1: expected closing brace'),
            ('fn f(x:i32){}\nfn f(y:i32){}', '2:1: duplicate function: f (first at 1:1)'),
            ('fn f(x:i32){}\nfn z(y:i32)', "2:12: expected '{'"),
        ]:
            with self.subTest(src=src), self.assertRaises(ValueError) as error:
                signatures(src, allow_fragment=True)
            self.assertIn(expected, str(error.exception))

    def test_signature_is_not_body_validation(self):
        src = 'fn f(a:[i32])->int{unknown}'
        self.assertEqual(signatures(src)['f'].result, 'int')
        with self.assertRaisesRegex(ValueError, 'undefined name'):
            parse_ir(src)

    def test_cli(self):
        cmd = [sys.executable, 'axiom.py', 'signatures']
        out = subprocess.check_output(cmd+['-'], cwd=ROOT, input='fn double(x: i32)', text=True)
        self.assertEqual(json.loads(out)[0]['name'], 'double')
        out = subprocess.check_output(cmd+['examples/functions.ax'], cwd=ROOT, text=True)
        self.assertEqual([sig['name'] for sig in json.loads(out)],
                         ['positives', 'total', 'doubled', 'main'])
        bad = subprocess.run(cmd+['-'], cwd=ROOT, input='fn f(a int)', text=True,
                             capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(bad.stdout, '')
        self.assertIn("1:8: expected ':'", bad.stderr)
