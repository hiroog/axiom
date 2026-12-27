import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from axiom import emit, parse_ir, runtime_parts
from profile_compiler import STAGES, measure, profile, summarize

ROOT = Path(__file__).resolve().parents[1]


class CompilerProfile(unittest.TestCase):
    def test_partition(self):
        src = (ROOT/'bootstrap/search_budget.ax').read_text()
        code, elapsed = measure(src, iter([0, 2, 5, 10, 17, 28]).__next__)
        self.assertEqual(elapsed, (2, 3, 5, 7, 11))
        self.assertEqual(code, emit(parse_ir(src).optimize(), 'auto', 1024))

    def test_rank_and_median(self):
        result = summarize([(1, 2, 3, 4, 10), (1, 2, 3, 4, 10000), (1, 2, 3, 4, 8)])
        self.assertEqual(result['top'], 'package')
        self.assertEqual(result['median_ns'], 20)
        self.assertEqual(result['share'], 0.5)
        self.assertEqual(summarize([(0,)*5])['share'], 0)

    def test_mixed_sources(self):
        paths = [ROOT/name for name in ('bootstrap/count_policy.ax', 'examples/positive.ax', 'bootstrap/endpoint.ax',
                                         'examples/range_shared.ax', 'examples/smallest.ax', 'examples/trace.ax')]
        result = profile(paths, 2)
        self.assertEqual(len(result['files']), len(paths))
        self.assertEqual(tuple(result['aggregate']['stages_ns']), STAGES)
        with self.assertRaises(ValueError):
            profile(paths, 0)
        with patch('profile_compiler.package_python', return_value='wrong'):
            with self.assertRaisesRegex(ValueError, 'generated code differs'):
                profile(paths, 1)

    def test_standalone_and_cache(self):
        runtime_parts.cache_clear()
        self.addCleanup(runtime_parts.cache_clear)
        for name, data, expected in [('examples/exact.ax', '3', '7'), ('examples/positive.ax', '[2,-1,3]', '10')]:
            code = emit(parse_ir((ROOT/name).read_text()).optimize(), 'auto', 1024)
            self.assertNotIn('AXIOM_BODY', code)
            output = subprocess.check_output([sys.executable, '-I', '-c', code], input=data, text=True)
            self.assertEqual(output.strip(), expected)
        self.assertEqual(runtime_parts.cache_info().misses, 1)

    def test_json(self):
        out = subprocess.check_output([sys.executable, ROOT/'profile_compiler.py',
                                       '--repeat', '2', '--json', ROOT/'bootstrap/lexer.ax'])
        report = json.loads(out)
        self.assertEqual(report['repeats'], 2)
        self.assertEqual(report['aggregate']['median_ns'], report['files'][0]['median_ns'])

class DeclarationProfile(unittest.TestCase):
    def test_split_partition(self):
        from profile_compiler import SPLIT
        source = (ROOT/'examples/functions.ax').read_text()
        code, elapsed = measure(source, iter([0, 1, 3, 6, 10, 15, 21]).__next__, split=True)
        self.assertEqual(elapsed, (1, 2, 3, 4, 5, 6))
        self.assertEqual(code, measure(source)[0])
        report = profile([ROOT/'examples/functions.ax', ROOT/'bootstrap/lexer.ax'], 2, split=True)
        self.assertEqual(tuple(report['aggregate']['stages_ns']), SPLIT)

    def test_compact_matches_public_tokens(self):
        from dataclasses import asdict
        from src.lexer import compiler_tokens, tokenize
        for source in ["fn f(n:i32) {\r\n if n<='🙂' {1} else {0}\r}",
                       '== => <= >= != -> -!+=; {} 123abc let foo_7',
                       *(path.read_text() for path in ROOT.glob('*/*.ax'))]:
            self.assertEqual([asdict(t) for t in tokenize(source)],
                             [t._asdict() for t in compiler_tokens(source)])

    def test_diagnostics_match(self):
        from src.lexer import compiler_tokens, tokenize
        for source in ["fn f(n:int){\r\n '🙂' @}", "a\rb\n'bad'", "fn f(x:i32){🤔}"]:
            with self.assertRaises(ValueError) as public:
                list(tokenize(source))
            with self.assertRaises(ValueError) as compact:
                list(compiler_tokens(source))
            self.assertEqual(str(public.exception), str(compact.exception))
        with self.assertRaisesRegex(ValueError, '1:1: expected'):
            parse_ir('bad header @')

    def test_split_cli(self):
        out = subprocess.check_output([sys.executable, ROOT/'profile_compiler.py',
                                       '--split-declarations', '--repeat', '1',
                                       '--json', ROOT/'bootstrap/endpoint.ax'])
        stages = json.loads(out)['aggregate']['stages_ns']
        self.assertIn('lex', stages)
        self.assertIn('signatures', stages)
        self.assertNotIn('declarations', stages)
