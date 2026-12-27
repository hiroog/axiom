import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from src.online import Learner


class ProfileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir='.')
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name).resolve() / 'demo.axiom-profile.json'
        self.fn = Learner(10, 1024)
        self.xs = list(range(64))
        self.fn(self.xs)
        self.fn.save(self.path)

    def test_restart_uses_second_arm(self):
        other = Learner(10, 1024)
        other.load(self.path)
        self.assertEqual(other.history, self.fn.history)
        self.assertEqual(other(self.xs), self.xs[:10])
        self.assertEqual(other.last, 'heap')

    def test_mismatch_or_corruption(self):
        for learner in [Learner(1, 1024), Learner(10, 42)]:
            with self.assertRaisesRegex(ValueError, 'incompatible'):
                learner.load(self.path)
        original = self.path.read_text()
        old = self.fn.history.copy()
        for raw in ['bad json', '[]', original.replace('sort', 'other'),
                    original.replace('1, {"sort"', '2, {"sort"')]:
            self.path.write_text(raw)
            with self.assertRaises(ValueError):
                self.fn.load(self.path)
            self.assertEqual(self.fn.history, old)

    def test_failed_replace(self):
        original = self.path.read_bytes()
        self.fn(self.xs)
        with patch('os.replace', side_effect=OSError):
            with self.assertRaises(OSError):
                self.fn.save(self.path)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_cli_and_standalone_share_state(self):
        root = Path(__file__).resolve().parents[1]
        self.path.unlink()
        for count, args in enumerate([['axiom.py', 'run', 'examples/smallest.ax', '--mode', 'learn'],
                                      ['examples/compiled.py']], 1):
            cmd = [sys.executable, *args, '--profile', str(self.path)]
            result = subprocess.run(cmd, cwd=root, input=json.dumps(self.xs),
                                    capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout), self.xs[:10])
            self.assertEqual(json.loads(self.path.read_text())['rows'][0][2], count)
        original = self.path.read_bytes()
        result = subprocess.run(cmd + ['--stream'], cwd=root, capture_output=True,
                                input=json.dumps(self.xs)+'\n[false]\n', text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.path.read_bytes(), original)

    def test_budget(self):
        for slow, expected in [(11, 32), (30, 64), (60, 128), (200, 256)]:
            costs = {'sort': 10, 'heap': slow}
            probes = [i for i in range(3, 513) if Learner.probe_due(i-1, costs)]
            self.assertEqual(probes, list(range(expected, 513, expected)))
