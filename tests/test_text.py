import ast
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import string
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from axiom import compile_fn, emit, parse, validate

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'examples/classify.ax').read_text(encoding='utf-8')


def reference(text):
    return [1 if ch in string.digits else 2 if ch in string.ascii_letters
            else 3 if ch in string.whitespace else 0 for ch in text]


def counts(text):
    labels = reference(text)
    return [labels.count(i) for i in range(4)]


class TextTests(unittest.TestCase):
    def test_sources(self):
        g = parse(SOURCE)
        funcs = [compile_fn(g, mode) for mode in ('auto', 'staged', 'fused')]
        for file in [*ROOT.glob('*/*.ax'), ROOT/'src/frontend.py', ROOT/'axiom.py']:
            text = file.read_bytes().decode('utf-8')
            expected = counts(text)
            for fn in funcs:
                self.assertEqual(fn(text), expected, file.name)

    def test_labels_and_unicode(self):
        g = parse(SOURCE.replace('.histogram(4)', ''))
        texts = ['', ''.join(map(chr, range(128))), 'ア𝄞🐾a\u0301１２٣\u3000\U0010ffff']
        for mode in ('auto', 'staged'):
            labels = compile_fn(g, mode)
            chars = compile_fn(parse('fn f(s:str)->[i32]{s.chars()}'), mode)
            for text in texts:
                self.assertEqual(labels(text), reference(text))
                self.assertEqual(chars(text), list(map(ord, text)))

    def test_filter_and_aggregate(self):
        g = parse(SOURCE.replace('-> [int]', '-> int').replace('.map(category).histogram(4)',
                                 ".filter(c=>c>' ').map(category).sum()"))
        for mode in ('auto', 'staged'):
            self.assertEqual(compile_fn(g, mode)(' 12abあ\t'), 6)
        g = parse('fn f(s:str){s.chars().map(x=>x-66).histogram(2)}')
        for mode in ('auto', 'staged'):
            self.assertEqual(compile_fn(g, mode)('ABBCD'), [2, 1])

    def test_shared_input_and_guard(self):
        g = parse('''fn score(c:i32){if c=='X' {1} else {0}}
          fn main(s:str){
            let xs=s.chars()
            let a=xs.filter(c=>c>80).map(score).sum()
            let b=xs.filter(c=>c<80).sum()
            a+b
          }''')
        for mode in ('auto', 'staged'):
            self.assertEqual(compile_fn(g, mode)('AXA'), 131)

    def test_literal_braces_quotes_and_escapes(self):
        for token, c in [("'{'", '{'), ("'}'", '}'), (r"'\''", "'"),
                         (r"'\\'", '\\'), ("'🙂'", '🙂'), (r"'\0'", '\0'),
                         (r"'\t'", '\t'), (r"'\n'", '\n'), (r"'\v'", '\v'),
                         (r"'\r'", '\r'), (r"'\f'", '\f')]:
            source = "fn f(c:i32){if c==TOKEN { TOKEN } else { -1 }}".replace('TOKEN', token)
            for mode in ('auto', 'discover'):
                fn = compile_fn(parse(source), mode)
                self.assertEqual(fn(ord(c)), ord(c))
                self.assertEqual(fn(-1), -1)

    def test_trace_order(self):
        g = parse('fn f(s:str) !io {s.chars().trace().sum()}')
        trace = StringIO()
        with redirect_stderr(trace):
            self.assertEqual(compile_fn(g, 'auto')('a0'), 145)
        self.assertEqual(trace.getvalue(), '97\n48\n')
        with self.assertRaises(ValueError):
            compile_fn(g, 'fused')

    def test_one_pass(self):
        tree = ast.parse(emit(parse(SOURCE), 'auto', 1024))
        body = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        self.assertEqual(sum(isinstance(n, ast.For) for n in ast.walk(body)), 1)
        self.assertFalse(any(isinstance(n, ast.ListComp) for n in ast.walk(body)))

    def test_invalid(self):
        for data in (1, None, ['x'], True, '\udfff'):
            with self.assertRaises(ValueError):
                validate(data, text=True)
        for src in ('fn f(s:str){s.sum()}', 'fn f(s:str){s.chars().chars()}',
                    'fn f(a:[i32]){a.chars().sum()}',
                    'fn f(s:str){s.chars().histogram(0)}',
                    'fn f(s:str){s.chars().histogram(65537)}',
                    'fn f(s:str){s.chars().histogram(4).sum()}',
                    'fn f(s:str){s.chars().map(missing).sum()}',
                    'fn f(c:i32){range(1,c).sum()} fn main(s:str){s.chars().map(f)}',
                    'fn f(c:i32) !io {if c<0 {0} else {1}} fn main(s:str){s.chars().map(f)}',
                    "fn f(c:i32){if c=='ab' {1} else {0}}",
                    r"fn f(c:i32){if c=='\w' {1} else {0}}"):
            with self.subTest(src=src), self.assertRaises(ValueError):
                parse(src)

    def test_cli_and_standalone(self):
        cmd = [sys.executable, 'axiom.py']
        code = subprocess.check_output(cmd+['build','examples/classify.ax'], text=True, cwd=ROOT)
        with TemporaryDirectory() as folder:
            path = Path(folder)/'data.ax'
            text = 'if x9\r\n🙂\r\n'
            path.write_bytes(text.encode('utf-8'))
            for args in (cmd+['run', 'examples/classify.ax'], [sys.executable, '-I', '-c', code]):
                out = subprocess.check_output(args+['--text-file', str(path)], cwd=ROOT, text=True)
                self.assertEqual(json.loads(out), counts(text))
                out = subprocess.check_output(args+['--stream'], cwd=ROOT, text=True,
                                               input=json.dumps(text)+'\n""\n')
                self.assertEqual(list(map(json.loads, out.splitlines())), [counts(text), [0]*4])
                bad = subprocess.run(args+['--text-file', str(path), '--stream'],
                                     text=True, capture_output=True, cwd=ROOT)
                self.assertNotEqual(bad.returncode, 0)
                self.assertEqual(bad.stdout, '')
