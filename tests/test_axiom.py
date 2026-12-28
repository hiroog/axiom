import os
import subprocess
import sys
import unittest
import random
from pathlib import Path
from axiom import parse, compile_fn, validate

class CompilerTests(unittest.TestCase):
    def test_redirected_build_preserves_localized_error(self):
        root = Path(__file__).resolve().parents[1]
        for encoding in ('cp932', 'ascii'):
            with self.subTest(encoding=encoding):
                code = subprocess.check_output(
                    [sys.executable, 'axiom.py', 'build', 'examples/smallest.ax'],
                    cwd=root, env=dict(os.environ, PYTHONIOENCODING=encoding))
                standalone = {'__name__': 'standalone'}
                exec(compile(code, 'program.py', 'exec'), standalone)
                with self.assertRaises(ValueError) as original:
                    validate([False])
                with self.assertRaises(ValueError) as generated:
                    standalone['validate']([False])
                self.assertEqual(str(original.exception), str(generated.exception))

    def test_parser(self):
        src = Path(__file__).resolve().parents[1].joinpath('examples/smallest.ax').read_text()
        self.assertEqual(parse(src), 10)
        for bad in [src+'!', src.replace('data.', 'other.'), src.replace('10','-1'),
                    src.replace('10','2147483648'), src.replace('i32','f64')]:
            with self.assertRaises(ValueError):
                parse(bad)

    def test_type(self):
        for bad in [[True], [1.0], [2**31], [-2**31-1], {}, None]:
            with self.assertRaises(ValueError):
                validate(bad)

    def test_equivalence(self):
        r = random.Random(123)
        cases = [[], [0], [2**31-1, -2**31, 0], [1]*2048,
                 list(range(2000)), list(range(2000, 0, -1))]
        cases += [[r.randrange(-99, 100) for _ in range(n)]
                  for n in (9,10,11,1023,1024,1025,3000) for _ in range(10)]
        for k in [0, 1, 10, 128, 4000]:
            for mode in ['auto', 'heap', 'sort', 'learn']:
                fn = compile_fn(k, mode)
                for xs in cases:
                    orig = xs.copy()
                    self.assertEqual(fn(xs), sorted(orig)[:k])
                    self.assertEqual(xs, orig)

if __name__ == '__main__':
    unittest.main()
