from dataclasses import asdict
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from bootstrap import COMPONENTS, LEXER, SYMBOLS, POLICY, ROOT, generate_lexer
from src.frontend import parse_ir
from src.lexer import tokenize
from src.ranges import lower_range

# Independent regex oracle for valid Axiom source files.
PATTERN = re.compile(
    r"(?P<space>[ \r\n\t\v\f]+)|(?P<character>'(?:\\.|[^\\'\r\n])')"
    r"|(?P<keyword>(?:fn|if|else|let)\b)|(?P<identifier>[A-Za-z_][A-Za-z_0-9]*)"
    r"|(?P<integer>[0-9]+)|(?P<operator>=>|->|[!<>=]=|[=<>!+*%-])"
    r"|(?P<punctuation>[()\[\]{},;:.])", re.ASCII)


def reference(source):
    pos = 0
    while pos < len(source):
        match = PATTERN.match(source, pos)
        if not match:
            raise AssertionError((source, pos))
        if match.lastgroup != 'space':
            prefix = source[:pos].replace('\r\n', '\n').replace('\r', '\n')
            yield dict(kind=match.lastgroup, text=match[0], start=pos, end=match.end(),
                       line=prefix.count('\n')+1, column=len(prefix.split('\n')[-1])+1)
        pos = match.end()


class LexerTests(unittest.TestCase):
    def test_example(self):
        items = list(tokenize('fn double(x: i32)'))
        self.assertEqual([t.text for t in items], ['fn','double','(','x',':','i32',')'])
        self.assertEqual([t.column for t in items], [1,4,10,11,12,14,17])
        self.assertEqual(items[5].kind, 'identifier')

    def test_corpus(self):
        for path in ROOT.glob('*/*.ax'):
            with self.subTest(name=path.name):
                source = path.read_bytes().decode()
                self.assertEqual([asdict(t) for t in tokenize(source)], list(reference(source)))
                self.assertEqual(list(tokenize(source, braces_only=True)),
                                 [t for t in tokenize(source) if t.text in ('{', '}')])
                self.assertEqual(parse_ir(source), parse_ir(source, bootstrap=True))

    def test_greedy_matching(self):
        source = 'fn1 _let if_ 12ab x2_y != == <= >= -> => !io -003 + * ([]{},;:.)'
        self.assertEqual([asdict(t) for t in tokenize(source)], list(reference(source)))
        self.assertEqual(list(tokenize(' \r\n\t\v\f')), [])

    def test_quotes_and_positions(self):
        source = "\r\n'🙂'\r\t'{' '}' '\\n' '\\'' '\\\\'\n   if"
        items = list(tokenize(source))
        self.assertEqual([asdict(t) for t in items], list(reference(source)))
        for t in items:
            self.assertEqual(source[t.start:t.end], t.text)
        self.assertEqual((items[-1].line, items[-1].column), (4, 4))

    def test_two_functions_and_quoted_braces(self):
        source = """fn main(c:i32){ classify(c) }
                    fn classify(c:i32){if c=='}' {'{'} else {'}'}}"""
        self.assertEqual(parse_ir(source), parse_ir(source, bootstrap=True))

    def test_error_position(self):
        for bad in ("''", "'xy'", "'\\z'", "'\n'", "'", '@', 'あ'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, '2:5:'):
                list(tokenize("fn\r\n'🙂' "+bad))
        with self.assertRaisesRegex(ValueError, '3:3:'):
            parse_ir('\nfn f(a:[i32]){\r\n  @}')

    def test_cli_file_and_stdin(self):
        cmd = [sys.executable, 'axiom.py', 'tokens']
        source = "fn f(x:i32)\r\n'🙂'"
        with TemporaryDirectory() as folder:
            path = Path(folder)/'input.ax'
            path.write_bytes(source.encode())
            for arg in ('-', str(path)):
                out = subprocess.check_output(cmd+[arg], cwd=ROOT, input=source.encode())
                self.assertEqual(json.loads(out), list(reference(source)))
        bad = subprocess.run(cmd+['-'], cwd=ROOT, input='fn x\n@', text=True, capture_output=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('2:1:', bad.stderr)
        self.assertEqual(bad.stdout, '')

    def test_clean_bootstrap(self):
        with TemporaryDirectory() as folder:
            target = Path(folder)
            shutil.copy(ROOT/'bootstrap.py', target)
            shutil.copytree(ROOT/'bootstrap', target/'bootstrap')
            shutil.copytree(ROOT/'src', target/'src',
                            ignore=shutil.ignore_patterns('__pycache__', '_[a-z]*.py'))
            subprocess.run([sys.executable, 'bootstrap.py'], cwd=folder, check=True)
            for generated, _ in COMPONENTS:
                self.assertEqual((target/'src'/generated.name).read_bytes(), generated.read_bytes())
            # A stale generated module must neither be imported nor silently
            # accepted during a check. The seed must be able to repair it.
            symbols = target/'src'/SYMBOLS.name
            symbols.write_text("raise RuntimeError('stale table')\n")
            cmd = [sys.executable, 'bootstrap.py']
            checked = subprocess.run(cmd+['--check'], cwd=folder, capture_output=True, text=True)
            self.assertNotEqual(checked.returncode, 0)
            self.assertIn('refresh _symbols.py', checked.stderr)
            self.assertNotIn('stale table', checked.stderr)
            subprocess.run(cmd, cwd=folder, check=True)
            self.assertEqual(symbols.read_bytes(), SYMBOLS.read_bytes())

            fit = Path(folder)/'bootstrap/interval_fit.ax'
            original = fit.read_text()
            fit.write_text(original.replace('hi > maximum', 'hi >= maximum'))
            rejected = subprocess.run(cmd, cwd=folder, capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('interval_fit mismatch', rejected.stderr)
            fit.write_text(original)
            for generated, _ in COMPONENTS:
                self.assertEqual((target/'src'/generated.name).read_bytes(), generated.read_bytes())

            interval = Path(folder)/'bootstrap/endpoint.ax'
            original = interval.read_text()
            interval.write_text(original.replace('scale < 0', 'scale > 0'))
            rejected = subprocess.run(cmd, cwd=folder, capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('endpoint mismatch', rejected.stderr)
            interval.write_text(original)
            for generated, _ in COMPONENTS:
                self.assertEqual((target/'src'/generated.name).read_bytes(), generated.read_bytes())

            # An unsafe rule must not replace any working component.
            policy = Path(folder)/'bootstrap/count_policy.ax'
            original = policy.read_text()
            policy.write_text(original.replace('may_overflow != 0 { keep }',
                                               'may_overflow != 0 { return_zero }'))
            rejected = subprocess.run(cmd, cwd=folder, capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('count policy mismatch', rejected.stderr)
            self.assertEqual((target/'src'/POLICY.name).read_bytes(), POLICY.read_bytes())
            policy.write_text(original)

            # A grammar disagreement must fail before updating any artifact.
            rules = Path(folder)/'bootstrap/symbols.ax'
            rules.write_text(rules.read_text().replace("'*' { 2 }", "'*' { 1 }"))
            rejected = subprocess.run(cmd, cwd=folder, capture_output=True, text=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn('symbols mismatch for ASCII 42', rejected.stderr)
            for generated, _ in COMPONENTS:
                self.assertEqual((target/'src'/generated.name).read_bytes(), generated.read_bytes())
        self.assertEqual(LEXER.read_text(), generate_lexer())
        normal = lower_range(parse_ir((ROOT/'bootstrap/lexer.ax').read_text()), 'auto')
        self.assertTrue(generate_lexer().endswith(normal + '\n'))
