"""Rebuild the compiler's search policy without importing discovery."""
import argparse
from pathlib import Path

from frontend import parse
from fusion import lower

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / '_search_budget.py'


def generate():
    source = (ROOT / 'search_budget.ax').read_text(encoding='utf-8')
    body = lower(parse(source), 'auto')
    return '# Generated from search_budget.ax by python bootstrap.py\n' + body + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    code = generate()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding='utf-8') != code:
            parser.error('run python bootstrap.py to refresh _search_budget.py')
    else:
        OUTPUT.write_text(code, encoding='utf-8')
