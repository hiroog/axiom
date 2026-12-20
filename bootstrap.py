"""Generate Axiom's compiler components and verify a second build with them."""
import argparse
from itertools import combinations_with_replacement, product
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from bounds import Choice, Fact
from frontend import parse_ir
from ranges import lower_range
from fusion import lower

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / '_search_budget.py'
LEXER = ROOT / '_lexer.py'
SYMBOLS = ROOT / '_symbols.py'
ENDPOINT = ROOT / '_endpoint.py'
POLICY = ROOT / '_count_policy.py'
COMPONENTS = ((LEXER, 'lexer.ax'), (SYMBOLS, 'symbols.ax'),
              (ENDPOINT, 'endpoint.ax'), (POLICY, 'count_policy.ax'), (OUTPUT, 'search_budget.ax'))


def seed_endpoint(data):
    lo, hi, a, b, upper = data
    return sorted((lo*a+b, hi*a+b))[upper]


def verify_endpoints(rule):
    # Test both sides of the i32 and i64 boundaries and exact large intermediates.
    edges = (-2**63, -2**31, -1, 0, 1, 2**31-1, 2**63-1)
    factors = (-2**31, -3, -1, 0, 1, 3, 2**31-1)
    shifts = (-2**31, -1, 0, 1, 2**31)
    for (lo, hi), a, b, upper in product(combinations_with_replacement(edges, 2),
                                          factors, shifts, (0, 1)):
        case = (lo, hi, a, b, upper)
        if rule(case) != seed_endpoint(case):
            raise ValueError(f'endpoint mismatch for {case}')


def seed_count(facts):
    # Independent reference for the first build and exhaustive comparison.
    if {Fact.MAY_OVERFLOW, Fact.TOO_WIDE, Fact.NO_STEPS}.intersection(facts):
        return Choice.KEEP
    if Fact.ZERO in facts:
        return Choice.RETURN_ZERO
    if Fact.VARIES in facts or Fact.LATE_FILTER in facts:
        return Choice.KEEP
    if Fact.SINGLE_INPUT in facts:
        return Choice.COUNT_VALUE
    return Choice.COUNT_MATCHES if Fact.FILTERED in facts else Choice.USE_LENGTH


def verify_policy(rule):
    for mask in range(1 << len(Fact)):
        facts = tuple(f.value for i, f in enumerate(Fact) if mask & (1 << i))
        if rule(facts) != seed_count(facts):
            raise ValueError(f'count policy mismatch for facts {facts}')


def compile_component(name, seed):
    source = (ROOT / name).read_text(encoding='utf-8')
    graph = parse_ir(source, bootstrap=seed)
    if graph.scalar or graph.unbounded:
        body = lower_range(graph, 'auto')
    else:
        body = lower(graph.optimize(), 'auto', count_rule=seed_count if seed else None,
                     endpoint=seed_endpoint if seed else None)
    return f'# Generated from {name} by python bootstrap.py\n{body}\n'


def generate():
    return compile_component('search_budget.ax', True)


def generate_lexer():
    return compile_component('lexer.ax', True)


def check_second_build(folder):
    # This process imports only the newly built tables, never stale installed copies.
    from _endpoint import main as endpoint
    from _count_policy import main as count_rule
    from lexer import classes, symbols
    verify_endpoints(endpoint)
    verify_policy(count_rule)
    for table in (classes, symbols):
        expected, actual = table(True), table(False)
        for i in range(128):
            if expected.get(chr(i), 0) != actual.get(chr(i), 0):
                raise ValueError(f'{table.__name__} mismatch for ASCII {i}')
    for path, name in COMPONENTS:
        rebuilt = compile_component(name, False).encode('utf-8')
        if (folder / path.name).read_bytes() != rebuilt:
            raise ValueError(f'second build differs for {name}')


def build():
    files = {path: compile_component(name, True).encode('utf-8') for path, name in COMPONENTS}
    with TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        for path, contents in files.items():
            (folder / path.name).write_bytes(contents)
        # A fresh interpreter avoids both module and classifier caches.
        check = '''import sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
from bootstrap import check_second_build
try:
    check_second_build(Path(sys.argv[1]))
except ValueError as error:
    sys.exit(str(error))
'''
        subprocess.run([sys.executable, '-I', '-B', '-c', check, str(folder), str(ROOT)],
                       check=True)
    return files


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        files = build()
    except (ValueError, subprocess.CalledProcessError) as error:
        parser.error(f'bootstrap failed before updating generated files: {error}')
    for path, contents in files.items():
        if args.check:
            if not path.exists() or path.read_bytes() != contents:
                parser.error(f'run python bootstrap.py to refresh {path.name}')
        else:
            path.write_bytes(contents)
    if args.check:
        print(f'bootstrap: {len(files)} components identical across both builds and disk, '
              f'{1 << len(Fact)} count decisions verified')
