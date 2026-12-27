import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from axiom import compile_fn, discover_plan, parse
from src.discovery import MIN_INPUT, STOP
from src.rulebook import FORMAT, MAX_BYTES, MAX_RULES, read_rules

ROOT = Path(__file__).resolve().parents[1]


def example(name):
    return parse((ROOT / name).read_text())


class RuleTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'rules.json'

    def test_other_program_no_sampler_or_write(self):
        cold = discover_plan(example('examples/pattern.ax'), rules=self.path)
        self.assertEqual(sum(len(p.samples) for p in cold.pieces), 10)
        with patch('axiom.compile_fn', side_effect=AssertionError), \
                patch('src.rulebook.NamedTemporaryFile', side_effect=AssertionError):
            warm = discover_plan(example('examples/pattern_alt.ax'), rules=self.path)
        self.assertEqual(warm.report().count('reused rule'), 2)
        self.assertEqual(warm.emit(), cold.emit())

    def test_wrong_rule_and_partial_hit(self):
        discover_plan(example('examples/pattern.ax'), rules=self.path)
        data = json.loads(self.path.read_text())
        data['rules'][1][1][0] = 999
        self.path.write_text(json.dumps(data))
        graph = example('examples/pattern_alt.ax')
        empty, positive = discover_plan(graph, rules=self.path).pieces
        self.assertFalse(empty.samples)
        self.assertTrue(positive.samples)
        self.assertEqual(positive.coeffs, (0, 2, 1))
        self.assertIn((0, 2, 1), read_rules(self.path))

    def test_false_prefix_rechecked(self):
        discover_plan(example('examples/pattern.ax'), rules=self.path)
        graph = example('examples/misleading.ax')
        piece, = discover_plan(graph, rules=self.path).pieces
        self.assertEqual(piece.counterexample, (6, 0, 120))
        self.assertEqual(compile_fn(graph, 'discover', rules=self.path)(6), 120)

    def test_short_proof_cannot_escape_interval(self):
        narrow = parse('fn f(n:i32){range(2147483646,n).sum()}')
        wider = parse('fn f(n:i32){range(2147483645,n).sum()}')
        discover_plan(narrow, rules=self.path)
        last = discover_plan(narrow, rules=self.path).pieces[-1]
        self.assertFalse(last.samples)
        self.assertEqual(last.proof, 'exhaustive')
        self.assertTrue(discover_plan(wider, rules=self.path).pieces[-1].samples)
        fn = compile_fn(wider, 'discover', rules=self.path)
        self.assertEqual(fn(STOP-1), 2147483645 + 2147483646)

    def test_roundtrip(self):
        for name in ('examples/pattern.ax', 'examples/squares.ax', 'examples/cancellation.ax', 'examples/misleading.ax'):
            graph = example(name)
            baseline = compile_fn(graph, 'auto')
            discover_plan(graph, rules=self.path)
            cached = compile_fn(graph, 'discover', rules=self.path)
            for n in (MIN_INPUT, -5, 0, 1, 2, 6, 10**6, STOP-1):
                self.assertEqual(cached(n), baseline(n))

    def test_reject_bad_files_without_replacing(self):
        invalid = ['{', '{}', 'x' * (MAX_BYTES + 1)]
        for row in ([], [[True, 1]], [[1, 0]], [['print(1)', 1]], [[1, 1]]*34):
            invalid.append(json.dumps({'format': FORMAT, 'rules': [row]}))
        invalid.append(json.dumps({'format': FORMAT, 'rules': [[[1, 1]]]*(MAX_RULES+1)}))
        for raw in invalid:
            self.path.write_text(raw)
            with self.assertRaises(ValueError):
                discover_plan(example('examples/pattern.ax'), rules=self.path)
            self.assertEqual(self.path.read_text(), raw)

    def test_no_save_on_fallback(self):
        graph = parse('fn f(n:i32){range(0,n).map(x=>' + '*'.join(['x']*32) + ').sum()}')
        self.assertTrue(discover_plan(graph, rules=self.path).fallback)
        self.assertFalse(self.path.exists())

    def test_cli(self):
        cmd = [sys.executable, 'axiom.py']
        opts = ['--mode', 'discover', '--rules', str(self.path)]
        r = subprocess.run(cmd+['check', 'examples/pattern.ax']+opts[2:], cwd=ROOT,
                           capture_output=True, text=True)
        self.assertIn('--rules requires', r.stderr)
        self.assertFalse(self.path.exists())
        subprocess.check_output(cmd+['check', 'examples/pattern.ax']+opts, cwd=ROOT)
        for action in ('run', 'build'):
            out = subprocess.check_output(cmd+[action, 'examples/pattern_alt.ax']+opts,
                                          input='10', cwd=ROOT, text=True)
            if action == 'build':
                self.path.unlink()
                out = subprocess.check_output([sys.executable, '-I', '-c', out],
                                              input='10', text=True)
            self.assertEqual(out.strip(), '120')
