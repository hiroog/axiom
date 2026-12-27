"""Generate Axiom's compiler components and verify a second build with them."""
import argparse
import ast
import inspect
from itertools import combinations_with_replacement, product
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from src.bounds import Choice, Fact, Fit
from src.frontend import parse_ir
from src.ranges import lower_range
from src.fusion import lower

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / 'src' / '_search_budget.py'
LEXER = ROOT / 'src' / '_lexer.py'
SYMBOLS = ROOT / 'src' / '_symbols.py'
INTERVAL = ROOT / 'src' / '_interval_fit.py'
ENDPOINT = ROOT / 'src' / '_endpoint.py'
POLICY = ROOT / 'src' / '_count_policy.py'
COMPONENTS = ((LEXER, 'lexer.ax'), (SYMBOLS, 'symbols.ax'),
              (ENDPOINT, 'endpoint.ax'), (INTERVAL, 'interval_fit.ax'),
              (POLICY, 'count_policy.ax'), (OUTPUT, 'search_budget.ax'))


def seed_fit(data):
    lo, hi, minimum, maximum = data
    if lo > hi or minimum > maximum:
        return Fit.INVALID
    intersection = max(lo, minimum), min(hi, maximum)
    if intersection[0] > intersection[1]:
        return Fit.OUTSIDE
    return Fit.SAFE if intersection == (lo, hi) else Fit.PARTIAL


def order_only(source):
    """Check the generated classifier before relying on finite order coverage."""
    def operand(node):
        return (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                and node.value.id == 'data' and isinstance(node.slice, ast.Constant)
                and type(node.slice.value) is int and 0 <= node.slice.value < 4)

    def decision(node):
        if isinstance(node, ast.Constant):
            return type(node.value) is int
        if not isinstance(node, ast.IfExp):
            return False
        test = node.test
        return (isinstance(test, ast.Compare) and len(test.ops) == 1
                and isinstance(test.ops[0], (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE))
                and operand(test.left) and operand(test.comparators[0])
                and decision(node.body) and decision(node.orelse))

    match ast.parse(source).body:
        case [ast.FunctionDef(name='main', body=[
            ast.Assign(targets=[ast.Name(id=target)], value=expr),
            ast.Return(value=ast.Name(id=result))])]:
            return target == result and decision(expr)
        case _:
            return False


def order_cases():
    # Replace distinct inputs in increasing order by 0, 1, ... . Equal
    # inputs keep the same rank. These are all weak orders of four values.
    for case in product(range(4), repeat=4):
        if len(set(case)) == max(case) + 1:
            yield case


def verify_fit(rule):
    if not order_only(inspect.getsource(rule)):
        raise ValueError('interval_fit must compare only its four inputs')
    for case in order_cases():
        if rule(case) != seed_fit(case):
            raise ValueError(f'interval_fit mismatch for {case}')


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


def compile_component(name, seed, *, endpoint=None):
    source = (ROOT / 'bootstrap' / name).read_text(encoding='utf-8')
    graph = parse_ir(source, bootstrap=seed)
    if graph.scalar or graph.unbounded:
        body = lower_range(graph, 'auto')
    else:
        body = lower(graph.optimize(), 'auto', count_rule=seed_count if seed else None,
                     endpoint=seed_endpoint if seed else endpoint, fit=seed_fit if seed else None)
    return f'# Generated from {name} by python bootstrap.py\n{body}\n'


def generate():
    return compile_component('search_budget.ax', True)


def generate_lexer():
    return compile_component('lexer.ax', True)


def check_second_build(folder):
    # This process imports only the newly built tables, never stale installed copies.
    from src._interval_fit import main as fit
    from src._endpoint import main as endpoint
    from src._count_policy import main as count_rule
    from src.lexer import classes, symbols
    verify_fit(fit)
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
sys.path.insert(0, sys.argv[2])
import src
src.__path__.insert(0, sys.argv[1])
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
              f'{1 << len(Fact)} count decisions, {sum(1 for _ in order_cases())} interval orders verified')
