from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from axiom import parse
from src.native import build_native, emit_c
from tests.test_scalar_native import has_gmp

ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, str(ROOT/'axiom.py')]


@unittest.skipUnless(has_gmp(), 'requires cc and GMP')
class Feedback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.source = cls.root/'square.ax'
        cls.source.write_text('fn f(n:int){n*n}')
        cls.graph = parse(cls.source.read_text())
        cls.trainer = cls.root/'trainer'
        # Substitute timing samples only. Use the actual C profile writer.
        code = emit_c(cls.graph, 'learn').replace(
            'observe(p, exact, start, now_ns());',
            'observe(p, exact, 1, (large == exact) ? 101 : 201);')
        build_native(code, cls.trainer)

    def train(self, data):
        path = self.root/(self._testMethodName+'.axprof')
        subprocess.run([self.trainer, '--stream', '--profile', path],
                       input=data, text=True, capture_output=True, check=True)
        return path

    def test_cli_freezes_without_file(self):
        path = self.train('3\n'*18 + '4294967296\n'*18)
        before = path.read_bytes()
        cmd = CLI + ['build', self.source, '--use-profile', path]
        code = subprocess.check_output(cmd+['--target', 'c'], text=True)
        self.assertIn('small=try large=exact', code)
        self.assertNotIn(str(path), code)
        exe = self.root/'frozen'
        subprocess.run(cmd+['--target', 'native', '-o', exe], check=True)
        self.assertEqual(path.read_bytes(), before)
        path.unlink()
        values = [1, -2**31, 2**31-1, 2**31, -2**31-1, 2**63, 10**100]
        result = subprocess.run([exe, '--stream', '--stats'], capture_output=True, check=True,
                                text=True, input=''.join(f'{x}\n' for x in values))
        self.assertEqual(result.stdout.splitlines(), [str(x*x) for x in values])
        self.assertIn('i64=3 wide=0 overflow=0 skipped=4', result.stderr)
        self.assertFalse(path.exists())

    def test_partial_and_unseen(self):
        path = self.train('3\n'*17)
        with self.assertRaisesRegex(ValueError, 'completed round'):
            emit_c(self.graph, use_profile=path)
        path = self.train('3\n')
        code = emit_c(self.graph, use_profile=path)
        self.assertIn('small=try large=auto', code)
        exe = self.root/'partial'
        build_native(code, exe)
        result = subprocess.run([exe, '--stats'], input=str(2**62),
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout, str(2**124)+'\n')
        self.assertIn('overflow=1', result.stderr)

    def test_invalid_profiles(self):
        path = self.train('3\n'*18)
        other = parse('fn f(n:int){n+n}')
        with self.assertRaisesRegex(ValueError, 'incompatible'):
            emit_c(other, use_profile=path)
        link = self.root/'link'
        link.symlink_to(path)
        with self.assertRaises(OSError):
            emit_c(self.graph, use_profile=link)
        data = path.read_bytes()
        for bad in (data[:-1], data+b'!', data[:90]+bytes([data[90]^1])+data[91:]):
            path.write_bytes(bad)
            with self.assertRaises(ValueError):
                emit_c(self.graph, use_profile=path)
            self.assertEqual(path.read_bytes(), bad)

    def test_reject_invalid_combinations(self):
        path = self.train('3\n'*18)
        for args in [['run'], ['build'], ['build', '--target', 'c', '--mode', 'learn']]:
            result = subprocess.run(CLI+args+[self.source, '--use-profile', path],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('--use-profile', result.stderr)
        for src in ['fn f(n:int){n}', 'fn f(a:[i32]){a.sum()}']:
            with self.assertRaisesRegex(ValueError, 'use-profile'):
                emit_c(parse(src), use_profile=path)
