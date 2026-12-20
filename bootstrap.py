"""Rebuild the compiler's search policy and lexical classifier without importing discovery."""
import argparse
from pathlib import Path

from frontend import parse_ir
from ranges import lower_range
from fusion import lower

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / '_search_budget.py'
LEXER = ROOT / '_lexer.py'


def generate():
    source = (ROOT / 'search_budget.ax').read_text(encoding='utf-8')
    body = lower(parse_ir(source, bootstrap=True).optimize(), 'auto')
    return '# Generated from search_budget.ax by python bootstrap.py\n' + body + '\n'


def generate_lexer():
    source = (ROOT / 'lexer.ax').read_text(encoding='utf-8')
    body = lower_range(parse_ir(source, bootstrap=True), 'auto')
    return '# Generated from lexer.ax by python bootstrap.py\n' + body + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    for path, code in ((LEXER, generate_lexer()), (OUTPUT, generate())):
        if args.check:
            if not path.exists() or path.read_text(encoding='utf-8') != code:
                parser.error(f'run python bootstrap.py to refresh {path.name}')
        else:
            path.write_text(code, encoding='utf-8')
