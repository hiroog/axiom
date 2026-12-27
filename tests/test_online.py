import subprocess
import sys
import unittest
from pathlib import Path

from axiom import compile_fn, emit
from src.online import Learner


class OnlineTests(unittest.TestCase):
    def test_timing_changes_choice_and_rechecks(self):
        # First sort is slow. Request 32 probes sort again.
        costs = [20, 10] + [10]*29 + [1]
        ticks = iter(t for cost in costs for t in (0, cost))
        fn = Learner(2, 1024, lambda: next(ticks))
        xs = [3, 1, 4, 1]
        arms = []
        for _ in costs:
            self.assertEqual(fn(xs), [1, 1])
            arms.append(fn.last)
        self.assertEqual(arms[:3], ['sort', 'heap', 'heap'])
        self.assertEqual(arms[31], 'sort')
        self.assertEqual(len(fn.history), 1)

    def test_reversal(self):
        # A slower heap observation raises its average above sort's.
        ticks = iter([0, 20, 0, 5, 0, 100, 0, 10])
        fn = Learner(1, 1024, lambda: next(ticks))
        for arm in ['sort', 'heap', 'heap', 'sort']:
            self.assertEqual(fn([2, 1]), [1])
            self.assertEqual(fn.last, arm)

    def test_context_and_instance_isolation(self):
        fn = compile_fn(1, 'learn')
        for xs in [list(range(32)), list(range(63)), list(range(64)),
                   list(reversed(range(32))), [1, 0]*16]:
            self.assertEqual(fn(xs), [0])
        self.assertEqual(len(fn.history), 4)
        self.assertFalse(compile_fn(1, 'learn').history)

    def test_standalone_stream(self):
        code = emit(2, 'learn', 1024)
        result = subprocess.run([sys.executable, '-I', '-c', code, '--stream'],
                                input='[3,1,1]\n[0,-1,4]\n[true]\n',
                                capture_output=True, text=True)
        self.assertEqual(result.stdout, '[1, 1]\n[-1, 0]\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('record 3', result.stderr)

    def test_run_stream(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run([sys.executable, 'axiom.py', 'run', 'examples/smallest.ax',
                                 '--mode', 'learn', '--stream'], cwd=root,
                                input='[9,0]\n[]\n', capture_output=True,
                                text=True, check=True)
        self.assertEqual(result.stdout, '[0, 9]\n[]\n')
