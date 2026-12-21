import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from axiom import emit, parse_ir, runtime_parts
from profile_compiler import STAGES, measure, profile, summarize

ROOT = Path(__file__).resolve().parent


class CompilerProfile(unittest.TestCase):
    def test_partition(self):
        src = (ROOT/'search_budget.ax').read_text()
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
        paths = [ROOT/name for name in ('count_policy.ax', 'positive.ax', 'endpoint.ax',
                                         'range_shared.ax', 'smallest.ax', 'trace.ax')]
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
        for name, data, expected in [('exact.ax', '3', '7'), ('positive.ax', '[2,-1,3]', '10')]:
            code = emit(parse_ir((ROOT/name).read_text()).optimize(), 'auto', 1024)
            self.assertNotIn('AXIOM_BODY', code)
            output = subprocess.check_output([sys.executable, '-I', '-c', code], input=data, text=True)
            self.assertEqual(output.strip(), expected)
        self.assertEqual(runtime_parts.cache_info().misses, 1)

    def test_json(self):
        out = subprocess.check_output([sys.executable, ROOT/'profile_compiler.py',
                                       '--repeat', '2', '--json', ROOT/'lexer.ax'])
        report = json.loads(out)
        self.assertEqual(report['repeats'], 2)
        self.assertEqual(report['aggregate']['median_ns'], report['files'][0]['median_ns'])
