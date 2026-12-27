from pathlib import Path
import subprocess
import tempfile
import unittest

from axiom import parse
from src.native import build_native, emit_c
from tests.test_scalar_native import has_gmp


@unittest.skipUnless(has_gmp(), 'requires cc and GMP')
class ScalarProfiles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.program = cls.root/'square'
        cls.code = emit_c(parse('fn f(n:int){n*n}'), 'learn')
        build_native(cls.code, cls.program)

    def setUp(self):
        self.path = self.root/(self._testMethodName + '.axprof')

    def invoke(self, data='3\n', program=None, *, profile=True):
        args = [program or self.program, '--stream', '--stats']
        if profile:
            args += ['--profile', self.path]
        return subprocess.run(args, text=True, input=data, capture_output=True, timeout=5)

    def test_resume_partial_and_decision(self):
        data = '3\n' * 7 + '4294967296\n' * 3
        first = self.invoke(data)
        self.assertEqual(first.stdout, '9\n'*7 + '18446744073709551616\n'*3)
        self.assertIn('saved small=7/0 large=3/0', first.stderr)
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        second = self.invoke('3\n'*11)
        self.assertIn('bucket=small rounds=1', second.stderr)
        self.assertIn('saved small=0/238 large=3/0', second.stderr)
        third = self.invoke()
        self.assertEqual(third.stdout, '9\n')
        self.assertEqual(second.stderr.splitlines()[1], third.stderr.splitlines()[1])
        self.assertIn('saved small=0/237 large=3/0', third.stderr)
        self.assertIn('skipped=' + str(int('choice=exact' in second.stderr)), third.stderr)
        self.assertIn('bucket=large rounds=1', self.invoke('4294967296\n'*15).stderr)

    def test_opt_in_and_incompatible(self):
        self.assertEqual(self.invoke(profile=False).returncode, 0)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.invoke().returncode, 0)
        before = self.path.read_bytes()
        for i, (source, mode) in enumerate([('n+1', 'learn'), ('n*n', 'auto'), ('n', 'learn')]):
            exe = self.root/f'alt{i}'
            build_native(emit_c(parse('fn f(n:int){'+source+'}'), mode), exe)
            result = self.invoke(program=exe)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, '')
            self.assertEqual(self.path.read_bytes(), before)

    def test_damaged(self):
        self.assertEqual(self.invoke().returncode, 0)
        raw = self.path.read_bytes()
        for data in (b'', raw[:-1], raw+b'!', raw[:100]+bytes([raw[100]^1])+raw[101:]):
            self.path.write_bytes(data)
            result = self.invoke()
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, '')
            self.assertEqual(self.path.read_bytes(), data)

    def test_keep_last_snapshot(self):
        self.assertEqual(self.invoke().returncode, 0)
        before = self.path.read_bytes()
        bad = self.invoke('4\nnull\n')
        self.assertEqual((bad.returncode, bad.stdout), (2, '16\n'))
        self.assertEqual(before, self.path.read_bytes())
        # Simulate a filesystem error at the last step of the real writer.
        exe = self.root/'rename_failure'
        build_native(self.code.replace('rename(tmp, path)', '(-1)'), exe)
        failed = self.invoke(program=exe)
        self.assertEqual(failed.returncode, 2)
        self.assertIn('cannot save', failed.stderr)
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(list(self.root.glob(self.path.name+'.*')))

    def test_symlink(self):
        target = self.root/'target'
        self.path.symlink_to(target)
        self.assertEqual(self.invoke().returncode, 2)
        self.assertFalse(target.exists())
        self.assertTrue(self.path.is_symlink())
