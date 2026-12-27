from pathlib import Path
import subprocess
import unittest

from src.frontend import parse
from src.native import emit_c, build_native
from tests.test_parallel import PLAN, prepare_openmp


class NativeProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        prepare_openmp(cls)
        cls.program = cls.folder / 'positive'
        build_native(emit_c(PLAN, 'learn', parallel=True), cls.program, parallel=True)
        cls.row = '[1' + ',2'*4095 + ']\n'

    def setUp(self):
        self.path = self.folder / (self._testMethodName + '.axprof')

    def invoke(self, data, program=None):
        return subprocess.run([program or self.program, '--stats', '--stream',
                               '--profile', self.path], input=data, capture_output=True,
                              text=True, timeout=10)

    def test_shared_across_processes(self):
        first = self.invoke(self.row * 2)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stderr.count('mode=simd'), 2)
        second = self.invoke(self.row)
        self.assertIn('mode=plain', second.stderr)
        self.assertEqual(second.stdout, '16382\n')
        self.assertNotIn(self.row.encode(), self.path.read_bytes())
        fresh = subprocess.run([self.program, '--stats'], input=self.row, text=True,
                               capture_output=True, check=True)
        self.assertIn('mode=simd', fresh.stderr)

    def test_invalid_stream_keeps_snapshot(self):
        self.assertEqual(self.invoke(self.row).returncode, 0)
        before = self.path.read_bytes()
        result = self.invoke(self.row+'[false]\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '16382\n')
        self.assertEqual(self.path.read_bytes(), before)

    def test_damaged_files_are_not_replaced(self):
        self.assertEqual(self.invoke(self.row).returncode, 0)
        raw = self.path.read_bytes()
        for bad in [b'', raw[:-1], raw+b'!', raw[:105]+bytes([raw[105]^1])+raw[106:]]:
            self.path.write_bytes(bad)
            result = self.invoke(self.row)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, '')
            self.assertEqual(self.path.read_bytes(), bad)

    def test_other_kernel_is_rejected(self):
        self.assertEqual(self.invoke(self.row).returncode, 0)
        before = self.path.read_bytes()
        alt = self.folder / 'alt'
        plan = parse('fn f(a:[i32]){a.map(x=>x*3).sum()}')
        build_native(emit_c(plan, 'learn', parallel=True), alt, parallel=True)
        result = self.invoke(self.row, alt)
        self.assertEqual(result.returncode, 2)
        self.assertIn('incompatible', result.stderr)
        self.assertEqual(self.path.read_bytes(), before)

    def test_save_failure_is_reported(self):
        self.path = self.folder / 'missing' / 'cache'
        result = self.invoke(self.row)
        self.assertEqual(result.returncode, 2)
        self.assertIn('cannot save', result.stderr)

    def test_symlink_does_not_replace_target(self):
        other = self.folder / 'other'
        other.write_bytes(b'keep')
        self.path.symlink_to(other)
        self.assertEqual(self.invoke(self.row).returncode, 2)
        self.assertEqual(other.read_bytes(), b'keep')
