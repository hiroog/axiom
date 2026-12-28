"""Parse Axiom's two pipeline forms and infer stage types and observable effects."""
from collections import defaultdict
from dataclasses import dataclass, replace
import re

from src.conditions import (CHAR, IF, analyze_scalar_node, canonical_condition, literal, parse_if,
                        parse_token_if, render, scalar_analysis)
from src.identities import Expansion, TooLarge
from src.signatures import Signature, position, signatures
from src.ranges import Bound, RANGE, endpoint
from src.polynomial import Expression, MAP, X, combine, parse_map

BRACE = re.compile(CHAR + r'|[{}]')
RESIDUE = re.compile(r'\.\s*filter\s*\(\s*([A-Za-z_]\w*)\s*=>\s*\1\s*%'
                     r'\s*([0-9]+)\s*(==|!=)\s*([0-9]+)\s*\)\s*', re.ASCII)
CHARS = re.compile(r'\.\s*chars\s*\(\s*\)\s*', re.ASCII)
CLASSIFY = re.compile(r'\.\s*map\s*\(\s*([A-Za-z_]\w*)\s*\)\s*', re.ASCII)
HIST = re.compile(r'\.\s*histogram\s*\(\s*([0-9]+)\s*\)\s*', re.ASCII)
HEADER = re.compile(r"""
    fn\s+(?P<name>[A-Za-z_]\w*)\s*\(\s*(?P<arg>[A-Za-z_]\w*)\s*:\s*(?P<input>\[\s*(?:i32|int)\s*\]|i32|int|str)
    (?P<extra>(?:\s*,\s*[A-Za-z_]\w*\s*:\s*int)*)\s*\)
    \s*(?:->\s*(?P<result>int|i32|\[\s*(?:i32|int)\s*\]))?\s*(?P<io>!io)?\s*
    \{\s*
""", re.VERBOSE | re.ASCII)
TAKE = re.compile(r'\.\s*sort\s*\(\s*\)\s*\.\s*take\s*\(\s*([0-9]+)\s*\)\s*', re.ASCII)
CHAR_FILTER = re.compile(r'\.\s*filter\s*\(\s*([A-Za-z_]\w*)\s*=>\s*\1\s*'
                         r'(>=|<=|==|!=|>|<)\s*(' + CHAR + r')\s*\)\s*', re.ASCII)
STAGE = re.compile(r"""
    \.\s*(filter|map)\s*\(\s*([A-Za-z_]\w*)\s*=>\s*\2\s*
    (>=|<=|==|!=|>|<|\+|-|\*)\s*(-?[0-9]+)\s*\)\s*
""", re.VERBOSE | re.ASCII)
TRACE = re.compile(r'\.\s*trace\s*\(\s*\)\s*', re.ASCII)
END = re.compile(r'\.\s*sum\s*\(\s*\)\s*', re.ASCII)
RANGE_END = re.compile(r'\.\s*(count|min|max)\s*\(\s*\)\s*', re.ASCII)
RANGE_INDEX = re.compile(r'\.\s*(nth|skip|take)\s*\(\s*(-?[0-9]+)\s*\)\s*', re.ASCII)
COMPARISONS = {'>', '>=', '<', '<=', '==', '!='}
ARITHMETIC = {'+', '-', '*'}


@dataclass(frozen=True)
class Stage:
    kind: str
    op: str = ''
    value: int = 0
    polynomial: Expression | None = None

    def infer(self, element):
        if self.polynomial is not None:
            return 'int', 'pure'
        if self.kind == 'trace':
            return element, '!io'
        if type(self.value) is not int or not -(2**31) <= self.value < 2**31:
            raise ValueError('expected an i32 literal')
        if self.op in COMPARISONS:
            result = 'bool'
        elif self.op in ARITHMETIC:
            result = 'int'
        else:
            raise ValueError('unsupported operator')
        expected = {'map': 'int', 'filter': 'bool'}[self.kind]
        if result != expected:
            raise ValueError(f'{self.kind} expects {expected}, got {result}')
        return (element if self.kind == 'filter' else result), 'pure'


@dataclass(frozen=True)
class Reduction:
    stages: tuple[Stage, ...]

    def analyze(self):
        element = 'i32'
        steps = []
        for i, stage in enumerate(self.stages, 1):
            try:
                element, effect = stage.infer(element)
            except ValueError as error:
                raise ValueError(f'stage {i}: {error}') from error
            steps.append((stage.kind, element, effect))
        return steps

    def strategy(self, mode):
        if mode not in ('auto', 'fused', 'staged'):
            raise ValueError('sum() supports auto, fused or staged')
        if any(effect == '!io' for _, _, effect in self.analyze()):
            if mode == 'fused':
                raise ValueError('cannot fuse trace(): !io requires stage order')
            return 'staged'
        return 'fused' if mode == 'auto' else mode


@dataclass(frozen=True)
class Value:
    kind: str
    dtype: str
    inputs: tuple[int, ...] = ()
    stage: Stage | None = None
    count: int = 0
    bounds: tuple[Bound, ...] = ()
    condition: tuple = ()
    integer: int = 0
    stride: int = 1


@dataclass(frozen=True)
class Graph:
    values: tuple[Value, ...]
    names: tuple[tuple[str, int], ...]
    result: int
    arity: int = 1

    @property
    def scalar(self):
        return self.values[0].dtype == 'i32'

    @property
    def unbounded(self):
        return self.values[0].dtype == 'int'

    @property
    def text(self):
        return self.values[0].dtype == 'str'

    def live(self):
        # Every dependency precedes its users. A trace is observable even if
        # no later expression refers to its result.
        keep = {self.result}
        for i in reversed(range(len(self.values))):
            node = self.values[i]
            if node.kind == 'trace':
                keep.add(i)
            if i in keep:
                keep.update(node.inputs)
        return keep

    def optimize(self):
        if self.scalar or self.unbounded or self.text:
            return self
        # Collapse an unbranched live graph to the existing backend IR.
        keep = self.live()
        current = self.result
        chain = []
        while current:
            node = self.values[current]
            if len(node.inputs) != 1:
                return self
            chain.append(node)
            current = node.inputs[0]
        if len(keep) != len(chain) + 1:
            return self
        if len(chain) == 1 and chain[0].kind == 'take':
            return chain[0].count
        if chain[0].kind == 'sum' and all(v.stage for v in chain[1:]):
            return Reduction(tuple(v.stage for v in reversed(chain[1:])))
        return self

    def strategy(self, mode):
        if self.unbounded:
            if mode not in ('auto', 'staged'):
                raise ValueError('int inputs support auto or staged')
            return 'exact' if mode == 'auto' else 'staged'
        if self.scalar:
            if mode not in ('auto', 'staged'):
                raise ValueError('range aggregations support auto or staged')
            if mode == 'staged':
                return 'staged'
            live = self.live()
            if any(self.values[i].kind in ('nth', 'skip', 'take') for i in live):
                return 'range-index'
            if any(self.values[i].kind in ('min', 'max') for i in live):
                return 'range-extrema'
            return 'closed-form'
        if mode not in ('auto', 'staged', 'fused'):
            raise ValueError('multiple operations require auto, staged or fused')
        if mode == 'staged':
            return 'staged'
        if any(self.values[i].kind in ('trace', 'take') for i in self.live()):
            if mode == 'fused':
                raise ValueError('cannot fuse independent !io or sort operations')
            return 'staged'
        return 'fused'

    def describe(self):
        live = self.live()
        trees, domains = scalar_analysis(self) if self.scalar or self.unbounded else ({}, {})
        labels = defaultdict(list)
        for name, idx in self.names:
            labels[idx].append(name)
        rows = []
        for i, node in enumerate(self.values):
            args = [f'%{idx}' for idx in node.inputs]
            if node.kind == 'literal':
                args.append(str(node.integer))
            if node.condition:
                args = [render(node, lambda j: f'%{j}', False)]
                simplified = render(node, lambda j: f'%{j}', tree=trees.get(i))
                if simplified != args[0]:
                    args.append('optimized: ' + simplified)
            if node.bounds:
                args = [bound.render('%0') for bound in node.bounds]
                if node.stride != 1:
                    args.append(str(node.stride))
            if node.kind in ('residue', 'exclude'):
                op = '!=' if node.kind == 'exclude' else '=='
                args.append(f'x % {node.count} {op} {node.integer}')
            if node.stage and node.stage.polynomial:
                args.append(node.stage.polynomial.text)
            elif node.stage and node.stage.op:
                args.append(f'x {node.stage.op} {node.stage.value}')
            if node.kind in ('take', 'skip', 'histogram', 'nth'):
                args.append(str(node.count))
            label = ', '.join(labels[i])
            note = ' !io' if node.kind == 'trace' else ''
            if i in domains and node.kind in ('if', '+', '-', '*'):
                lo, hi, _ = domains[i]
                if isinstance(lo, int) and isinstance(hi, int):
                    note += f' range=[{lo}, {hi}]'
            if i not in live:
                note += ' [dead]'
            rows.append(f'%{i} = {node.kind}({", ".join(args)}) : {node.dtype}{note}'
                        + (f'  # {label}' if label else ''))
        return '\n'.join(rows + [f'return %{self.result}'])


def seed_signatures(source):
    """Independent regex path for regenerating the lexer and compiler policy."""
    functions = {}
    pos = len(source) - len(source.lstrip())
    while True:
        header = HEADER.match(source, pos)
        if not header:
            raise ValueError(f'expected function declaration at character {pos+1}')
        name = header['name']
        if name in functions:
            raise ValueError(f'duplicate function: {name}')
        depth = 1
        for brace in BRACE.finditer(source, header.end()):
            if brace[0] in ('{', '}'):
                depth += 1 if brace[0] == '{' else -1
                if not depth:
                    break
        else:
            raise ValueError(f'missing closing brace for {name}')
        result = header['result']
        functions[name] = Signature(name, header['arg'], ''.join(header['input'].split()),
                                    ''.join(result.split()) if result else None,
                                    bool(header['io']), *position(source, pos),
                                    header.end(), brace.start(),
                                    tuple(re.findall(r',\s*([A-Za-z_]\w*)', header['extra'], re.ASCII)))
        pos = brace.end()
        while pos < len(source) and source[pos].isspace():
            pos += 1
        if pos == len(source):
            return functions


def parse_ir(source, *, bootstrap=False):
    """Collect signatures first, then type-check each body in its own scope."""
    return build_ir(source, *read_declarations(source, bootstrap=bootstrap), bootstrap=bootstrap)


def read_declarations(source, *, bootstrap=False):
    from src.lexer import symbols, tokenize
    priority = symbols(bootstrap)
    bodies = {}
    if bootstrap:
        functions = seed_signatures(source)
        stream = tokenize(source, seed=True)
        for name, sig in functions.items():
            bodies[name] = []
            for token in stream:
                if token.start == sig.body_end:
                    break
                if token.start >= sig.body_start:
                    bodies[name].append(token)
    else:
        functions = signatures(source, bodies=bodies)
    return functions, bodies, priority


def build_ir(source, functions, bodies, priority, *, bootstrap=False, reuse=None, record=None,
             source_overrides=None):
    multi = len(functions) > 1
    entry = 'main' if multi else next(iter(functions))
    if entry not in functions:
        raise ValueError('multiple functions require fn main')
    if multi and 'range' in functions:
        raise ValueError('reserved function name: range')
    graphs = {}
    active = []
    remaining = 65536
    dependencies = {}
    costs = {}

    def build(name, *, allow_io=True):
        if name not in functions:
            raise ValueError(f'undefined function: {name}')
        if not allow_io and functions[name].io:
            raise ValueError(f'call to {name} requires !io')
        if record is not None and active:
            # Record every edge, even when another caller built the helper.
            dependencies[active[-1]].setdefault(name, None)
        if name in graphs:
            return graphs[name]
        if name in active:
            raise ValueError('recursive call: ' + ' -> '.join(active + [name]))
        if len(active) >= 64:
            raise ValueError('function nesting exceeds 64')
        active.append(name)
        if record is not None:
            dependencies[name] = {}
            costs[name] = 0
        if reuse is not None and name in reuse:
            graph, children, cost = reuse[name]
            # Preserve traversal order, the nesting limit and expansion budget.
            for child in children:
                build(child)
            charge(cost)
        else:
            # Local edits can pair the edited function with snapshot callers.
            # Each body must use the source matching its own token offsets.
            body_source = source_overrides.get(name, source) if source_overrides else source
            graph = parse_body(body_source, functions[name], bodies[name], name == entry,
                               multi, build, charge, priority, bootstrap)
        if record is not None:
            record[name] = graph, tuple(dependencies[name]), costs[name]
        active.pop()
        graphs[name] = graph
        return graph

    def charge(amount=1):
        nonlocal remaining
        if record is not None:
            costs[active[-1]] += amount
        remaining -= amount
        if remaining < 0:
            raise ValueError('function expansion exceeds 65536 operations')

    result = build(entry)
    for name in functions:
        build(name)
    return result


def canonical_polynomial(nodes, result):
    """Rebuild a small unary int expression from its exact coefficients."""
    values = [X]
    for node in nodes[1:]:
        if node.kind == 'literal':
            values.append((node.integer,))
        elif node.kind in ('+', '-', '*'):
            a, b = node.inputs
            try:
                values.append(combine(values[a], node.kind, values[b]))
            except ValueError:
                # Polynomial limits are optimization limits, not syntax errors.
                return None
        else:
            return None

    coeffs = values[result]
    # Keep generated literals within the same range as parsed literals.
    if any(not -(1 << 31) <= c < (1 << 31) for c in coeffs):
        return None
    out = [nodes[0]]
    constants = {}

    def constant(number):
        if number not in constants:
            constants[number] = len(out)
            out.append(Value('literal', 'int', integer=number))
        return constants[number]

    def binary(op, left, right):
        out.append(Value(op, 'int', (left, right)))
        return len(out) - 1

    # Preserve the compact shared base of (x+k)^2 instead of expanding it.
    if len(coeffs) == 3 and coeffs[2] == 1 and coeffs[1]**2 == 4*coeffs[0]:
        k = coeffs[1] // 2
        base = binary('+', 0, constant(k)) if k else 0
        value = binary('*', base, base)
    elif len(coeffs) == 1:
        value = constant(coeffs[0])
    else:
        # Horner form, retaining the existing doubling convention.
        top = coeffs[-1]
        if top == 1:
            value = 0
        elif top == 2:
            value = binary('+', 0, 0)
        else:
            value = binary('*', 0, constant(top))
        for i in range(len(coeffs)-2, -1, -1):
            if coeffs[i]:
                value = binary('+', value, constant(coeffs[i]))
            if i:
                value = binary('*', value, 0)
    # Avoid expanding compact factorizations or increasing inlining costs.
    if len(out) > len(nodes):
        return None
    return out, value


def canonical_multivariate(nodes, result, arity):
    """Use input IDs as the factors in each bounded sparse monomial."""
    expansion = Expansion()
    polys = [{(i,): 1} for i in range(arity)]
    try:
        for node in nodes[arity:]:
            if node.kind == 'literal':
                polys.append({(): node.integer} if node.integer else {})
            elif node.kind in ('+', '-', '*'):
                a, b = node.inputs
                polys.append(expansion.combine(polys[a], node.kind, polys[b]))
            else:
                return None
    except TooLarge:
        return None

    terms = polys[result]
    if any(not -(1 << 31) <= c < (1 << 31) for c in terms.values()):
        return None
    out = nodes[:arity]
    shared = {}

    def add(node):
        if node not in shared:
            shared[node] = len(out)
            out.append(node)
        return shared[node]

    def binary(op, left, right):
        return add(Value(op, 'int', (left, right)))

    def emit(poly):
        # Factor the most frequent variable, breaking ties by parameter order.
        counts = defaultdict(int)
        for key in poly:
            for i in set(key):
                counts[i] += 1
        if not counts:
            return add(Value('literal', 'int', integer=poly.get((), 0)))
        x = min(counts, key=lambda i: (-counts[i], i))
        quotient, rest = {}, {}
        for key, c in poly.items():
            if x in key:
                pos = key.index(x)
                quotient[key[:pos] + key[pos+1:]] = c
            else:
                rest[key] = c
        if quotient == {(): 1}:
            value = x
        elif quotient == {(): 2}:
            value = binary('+', x, x)
        else:
            value = binary('*', x, emit(quotient))
        if not rest:
            return value
        if all(c < 0 and c != -(1 << 31) for c in rest.values()):
            return binary('-', value, emit({key: -c for key, c in rest.items()}))
        return binary('+', value, emit(rest))

    # Recognize squares of signed sums only after checking every term.
    diagonal = [i for i in range(arity) if terms.get((i, i)) == 1]
    root = {}
    if len(diagonal) >= 2 and len(terms) == len(diagonal)*(len(diagonal)+1)//2:
        first = diagonal[0]
        root = {(i,): 1 if i == first or terms.get((first, i)) == 2 else -1
                for i in diagonal}
    try:
        if root and expansion.combine(root, '*', root) == terms:
            base = emit(root)
            value = binary('*', base, base)
        else:
            value = emit(terms)
    except TooLarge:
        return None
    if len(out) > len(nodes):
        return None
    return out, value


def parse_body(source, header, tokens, entry, multi, build, charge, priority, bootstrap):
    dtype = header.input
    end = header.body_end
    if entry and dtype not in ('i32', 'int', '[i32]', 'str'):
        raise ValueError('entry input must be i32, int, [i32] or str')
    text = dtype == 'str'
    if text and not entry:
        raise ValueError('str is supported only on the entry function')
    scalar = dtype == 'i32'
    params = (header.argument, *header.extra)
    nodes = [Value('input', dtype) for _ in params]
    names = {name: i for i, name in enumerate(params)}

    def resolve(name):
        if name not in names:
            raise ValueError(f'undefined name: {name}')
        return names[name]

    shared = {}
    calls = {}

    def append(node):
        if multi:
            charge()
        return intern(node)

    def intern(node):
        # Equal pure operations on identical IR inputs can share a result.
        # Each trace must still run at its original point in call order.
        index = len(nodes)
        if node.kind != 'trace':
            existing = shared.setdefault(node, index)
            if existing != index:
                return existing
        nodes.append(node)
        return index

    ranges = {}
    forms = {}
    analyzed = 0

    def analyze_prefix():
        nonlocal analyzed
        while analyzed < len(nodes):
            analyze_scalar_node(analyzed, nodes[analyzed], ranges, forms)
            analyzed += 1

    def inline(callee, args):
        charge()
        # IDs are immutable and local to this caller. Arguments (including
        # their effects) have already been parsed before looking up the call.
        key = callee, tuple(args)
        hit = calls.get(key)
        if hit is not None:
            result, cost = hit
            charge(cost)
            return result
        graph = build(callee, allow_io=header.io)
        expected = graph.values[0].dtype
        if len(args) != graph.arity:
            expected_args = 'one argument' if graph.arity == 1 else f'{graph.arity} arguments'
            raise ValueError(f'{callee} expects {expected_args}, got {len(args)}')
        for arg in args:
            if nodes[arg].dtype != expected:
                raise ValueError(f'{callee} expects {expected}, got {nodes[arg].dtype}')
        if scalar and expected == '[int]':
            raise ValueError('range arrays cannot be passed to array helpers')
        # Use value IDs, never substitute identifiers in source text.
        ids = list(args)
        pure = True
        for node in graph.values[graph.arity:]:
            if node.kind == 'trace':
                pure = False
            if node.inputs:
                inputs = tuple(ids[i] for i in node.inputs)
                if inputs != node.inputs:
                    node = replace(node, inputs=inputs)
            if (node.kind == 'if' and pure_helper and token_count <= 64
                    and len(nodes) <= 64 and len(graph.values) <= 64):
                # Charge the original node once, just as on a cached call.
                # Only earlier values can be inputs to this condition.
                charge()
                ids.append(conditional(node.condition, node.inputs, intern))
            else:
                ids.append(append(node))
        result = ids[graph.result]
        if pure:
            # A hit must consume the same expansion budget as a full replay.
            calls[key] = result, len(graph.values) - graph.arity
        return result

    stage_number = 0

    def pipeline(current, pos, binding):
        nonlocal stage_number
        while source.startswith('.', pos):
            dtype = nodes[current].dtype
            if dtype == 'str' and (match := CHARS.match(source, pos)):
                current = append(Value('chars', '[i32]', (current,)))
                pos = match.end()
                continue
            if not dtype.startswith('['):
                raise ValueError('array operation on scalar int')
            if scalar and (match := RESIDUE.match(source, pos)):
                if nodes[current].kind not in ('range', 'clip', 'residue', 'exclude'):
                    raise ValueError('range filters must precede map(), skip() and take()')
                modulus, remainder = literal(match[2]), literal(match[4])
                if not 0 <= remainder < modulus:
                    raise ValueError('expected 0 <= remainder < modulus')
                kind = 'exclude' if match[3] == '!=' else 'residue'
                current = append(Value(kind, '[int]', (current,),
                                       count=modulus, integer=remainder))
                pos = match.end()
                continue
            if scalar and (match := MAP.match(source, pos)):
                poly, pos = parse_map(source, match, priority)
                stage = Stage('map', polynomial=poly)
                current = append(Value('map', '[int]', (current,), stage))
                continue
            simple = None if text else STAGE.match(source, pos)
            if text and (match := CLASSIFY.match(source, pos)):
                helper = build(match[1], allow_io=False)
                result = helper.values[helper.result]
                if (dtype != '[i32]' or not helper.scalar or result.kind != 'if'
                        or result.inputs != (0,)):
                    raise ValueError('map requires an i32 classifier returning an if on its input')
                current = append(Value('classify', '[int]', (current,), condition=result.condition))
            elif text and (match := HIST.match(source, pos)):
                size = match[1]
                if len(size) > 5 or not 1 <= int(size) <= 65536:
                    raise ValueError('histogram size must be 1..65536')
                if binding or match.end() != end:
                    raise ValueError('histogram must be the final operation')
                current = append(Value('histogram', '[int]', (current,), count=int(size)))
            elif not text and not simple and (match := MAP.match(source, pos)):
                # Normalize an affine lambda into existing typed map stages.
                expr, pos = parse_map(source, match, priority)
                if len(expr.coeffs) > 2:
                    raise ValueError('array map requires an affine expression')
                b = expr.coeffs[0]
                a = expr.coeffs[1] if len(expr.coeffs) == 2 else 0
                if not all(-2**31 <= k < 2**31 for k in (a, b)):
                    raise ValueError('normalized array map coefficients must fit i32')
                stage_number += 1
                if a != 1 or not b:
                    current = append(Value('map', '[int]', (current,), Stage('map', '*', a)))
                if b:
                    current = append(Value('map', '[int]', (current,), Stage('map', '+', b)))
                continue
            elif match := END.match(source, pos):
                current = append(Value('sum', 'int', (current,)))
            elif scalar and (match := RANGE_END.match(source, pos)):
                current = append(Value(match[1], 'int', (current,)))
            elif scalar and (match := RANGE_INDEX.match(source, pos)):
                kind = match[1]
                digits = match[2].lstrip('0') or '0'
                if len(digits) > 10 or not 0 <= int(digits) < 2**31:
                    raise ValueError(f'{kind} argument must be in 0..2147483647')
                current = append(Value(kind, 'int' if kind == 'nth' else dtype,
                                       (current,), count=int(digits)))
            elif match := TAKE.match(source, pos):
                digits = match[1].lstrip('0') or '0'
                if len(digits) > 10 or int(digits) >= 2**31:
                    raise ValueError('take の件数は 0〜2147483647 です')
                if current != 0 or dtype != '[i32]':
                    raise ValueError('sort().take() requires the input array')
                current = append(Value('take', '[i32]', (current,), count=int(digits)))
            else:
                if match := TRACE.match(source, pos):
                    if not header.io:
                        raise ValueError('trace() requires !io before the function body')
                    stage = Stage('trace')
                elif text and (match := CHAR_FILTER.match(source, pos)):
                    stage = Stage('filter', match[2], literal(match[3]))
                elif match := (STAGE.match(source, pos) if text else simple):
                    kind, _, op, digits = match.groups()
                    if len(digits.lstrip('-')) > 10:
                        raise ValueError('expected an i32 literal (up to 10 digits)')
                    stage = Stage(kind, op, int(digits))
                else:
                    raise ValueError(f'unknown or malformed operation at character {pos+1}')
                if scalar and stage.kind != 'map':
                    if (stage.kind != 'filter' or stage.op not in COMPARISONS
                            or nodes[current].kind not in ('range', 'clip', 'residue', 'exclude')):
                        raise ValueError('range filters must precede map(), skip() and take()')
                stage_number += 1
                try:
                    element, _ = stage.infer(dtype[1:-1])
                except ValueError as error:
                    raise ValueError(f'stage {stage_number}: {error}') from error
                kind = 'clip' if scalar and stage.kind == 'filter' else stage.kind
                current = append(Value(kind, f'[{element}]', (current,), stage))
            pos = match.end()
        return current, pos

    token_count = len(tokens)
    # Keep token locations until type checking has resolved each operand.
    index = 0

    def peek(offset=0):
        return tokens[index+offset].text if index+offset < token_count else ''

    def fail(message, token=None):
        if token is None and index < token_count:
            token = tokens[index]
        line, col = (token.line, token.column) if token else position(source, end)
        raise ValueError(f'{line}:{col}: {message}')

    def take(expected=None):
        nonlocal index
        if index == token_count or (expected and peek() != expected):
            fail(f'expected {expected!r}' if expected else 'expected an expression')
        index += 1
        return tokens[index-1]

    def skip_to(offset):
        nonlocal index
        # The specialized range, conditional and stage parsers return offsets.
        while index < token_count and tokens[index].start < offset:
            index += 1
        if (tokens[index].start if index < token_count else end) != offset:
            fail('invalid expression boundary')

    pure_helper = not entry and not header.io and dtype == 'int'

    def reduced_branch(tree, inputs, emit):
        kind = tree[0]
        if kind == 'ref':
            return inputs[tree[1]]
        if kind == 'lit':
            return emit(Value('literal', 'int', integer=tree[1]))
        operands = tuple(reduced_branch(t, inputs, emit) for t in tree[1:])
        return emit(Value(kind, 'int', operands))

    def conditional(tree, inputs, emit=append):
        if pure_helper and token_count <= 64:
            if len(nodes) <= 64:
                analyze_prefix()
                tree, inputs = canonical_condition(tree, inputs, ranges, forms)
            else:
                tree, inputs = canonical_condition(tree, inputs)
            if tree[0] != 'if':
                return reduced_branch(tree, inputs, emit)
        return emit(Value('if', 'int', inputs, condition=tree))

    def primary(depth):
        if depth > 64:
            fail('expression nesting exceeds 64')
        t = take()
        if t.text == '(':
            value = expression(1, depth+1)
            take(')')
        elif t.kind == 'integer' or t.text == '-':
            digits = t.text
            if t.text == '-':
                if index >= token_count or tokens[index].kind != 'integer':
                    fail('expected digits after minus')
                digits += take().text
            try:
                number = literal(digits)
            except ValueError:
                fail('integer literal must fit i32', t)
            value = append(Value('literal', 'int', integer=number))
        elif t.text == 'if' and not bootstrap and peek(1) in COMPARISONS:
            tree, inputs = parse_token_if(peek, take, fail, resolve, nodes, priority)
            value = conditional(tree, inputs)
        elif t.text == 'if' and bootstrap and IF.match(source, t.start):
            tree, inputs, offset = parse_if(source, t.start, resolve, nodes)
            value = conditional(tree, inputs)
            skip_to(offset)
        elif scalar and t.text == 'range' and (match := RANGE.match(source, t.start)):
            bounds = tuple(endpoint(part, resolve) for part in match.groups()[:2])
            stride = literal(match[3] or '1')
            if stride == 0:
                raise ValueError('range step must not be zero')
            inputs = (0,) if any(b.dynamic for b in bounds) else ()
            value = append(Value('range', '[int]', inputs, bounds=bounds, stride=stride))
            skip_to(match.end())
        elif t.kind in ('identifier', 'keyword'):
            # A named value at the end of a binding may be followed by
            # a new, parenthesized result on the next line.
            if peek() == '(' and not (binding and depth == 0 and t.text in names
                                       and t.line < tokens[index].line):
                take()
                args = [expression(1, depth+1)]
                while peek() == ',':
                    take()
                    args.append(expression(1, depth+1))
                take(')')
                value = inline(t.text, args)
            else:
                if t.text not in names:
                    fail(f'undefined name: {t.text}', t)
                value = names[t.text]
        else:
            fail('expected an expression', t)
        if peek() == '.':
            value, offset = pipeline(value, tokens[index].start, binding)
            skip_to(offset)
        return value

    def expression(minimum=1, depth=0):
        left = primary(depth)
        while priority.get(peek(), 0) >= minimum:
            op = take()
            right = expression(priority[op.text]+1, depth)
            if nodes[left].dtype not in ('int', 'i32') or nodes[right].dtype not in ('int', 'i32'):
                fail('scalar arithmetic requires two int values', op)
            left = append(Value(op.text, 'int', (left, right)))
        return left

    while True:
        binding = (peek() == 'let' and peek(1) not in ('(', '.', '')
                   and priority.get(peek(1), 0) <= 0)
        if binding:
            take()
            label = take()
            if label.kind not in ('identifier', 'keyword'):
                fail('expected a variable name', label)
            if label.text in names or label.text == 'let':
                fail(f'duplicate or reserved name: {label.text}', label)
            take('=')
        current = expression()
        if not binding:
            break
        names[label.text] = current
        if peek() == ';':
            take()
        elif index < token_count and tokens[index-1].line == tokens[index].line:
            fail('expected newline or semicolon after let')

    if index != token_count:
        fail(f'unexpected token {peek()!r}')
    result = nodes[current].dtype
    if text and result.startswith('[') and nodes[current].kind != 'histogram':
        current = append(Value('collect', result, (current,)))
    if (entry or scalar) and result != 'int' and (scalar or nodes[current].kind not in ('take', 'collect', 'histogram')):
        if scalar:
            raise ValueError('expected sum(), count(), min(), max() or nth(index)')
        raise ValueError('expected a final sum() or sort().take(k)')
    declared = header.result
    if declared and declared != result:
        raise ValueError(f'{header.line}:{header.column}: {header.name}: declared {declared}, inferred {result}')
    # Canonicalize simple pure int helpers before inlining, so cold and
    # incremental callers see exactly the same nodes and expansion costs.
    # Inlined pure callees already refer to caller value IDs. Bound their
    # combined size too, since a short call can expand to a large graph.
    if pure_helper and token_count <= 64 and (not calls or len(nodes) <= 64):
        # Bindings already refer to checked value IDs. A new polynomial graph
        # has its own IDs, so only the parameters survive the rewrite.
        if len(params) == 1:
            normalized = canonical_polynomial(nodes, current)
        else:
            normalized = canonical_multivariate(nodes, current, len(params))
        if normalized is not None:
            nodes, current = normalized
            names = {name: i for i, name in enumerate(params)}
    if pure_helper and len(names) == len(params):
        n = len(params)
        op = nodes[current]
        if current == n + 1 and op.kind in ('+', '*') and nodes[n].kind == 'literal':
            left, right = sorted(op.inputs)
            if left < n and right == n:
                if op.kind == '*' and nodes[n].integer == 2:
                    nodes[n:] = [Value('+', 'int', (left, left))]
                    current = n
                else:
                    nodes[current] = replace(op, inputs=(left, right))
        elif current == n and op.kind in ('+', '*'):
            nodes[current] = replace(op, inputs=tuple(sorted(op.inputs)))
    return Graph(tuple(nodes), tuple(names.items()), current, len(params))


def parse(source):
    return parse_ir(source).optimize()


def explain(plan, mode):
    if isinstance(plan, int):
        if mode not in ('auto', 'sort', 'heap', 'learn'):
            raise ValueError('sort().take() supports auto, sort, heap or learn')
        return f'input: [i32]\nresult: [i32]\neffects: pure\nselection: {mode}'
    strategy = plan.strategy(mode)
    if isinstance(plan, Graph) and (plan.scalar or plan.unbounded):
        dtype = plan.values[0].dtype if plan.arity == 1 else '(' + ', '.join(['int']*plan.arity) + ')'
        return f'input: {dtype}\nresult: int\neffects: pure\nstrategy: {strategy}'
    if isinstance(plan, Graph):
        io = any(v.kind == 'trace' for v in plan.values)
        reason = ('share element computations across sums' if strategy == 'fused'
                  else 'preserve stage order')
        if plan.text and strategy == 'fused':
            reason = 'process code points in one pass'
        elif strategy == 'fused' and plan.values[0].dtype == '[i32]':
            from src.segments import combine_sums
            combined = combine_sums(plan)
            if combined:
                if not combined.parts and not combined.powers:
                    reason = 'constant result after exact cancellation'
                elif not combined.parts or (len(combined.parts) == 1
                                            and not combined.parts[0].tests()
                                            and combined.parts[0].a == 0):
                    reason = 'result depends only on input length'
                else:
                    reason = 'combine contributions over disjoint input intervals'
        return (f'input: {plan.values[0].dtype}\nresult: {plan.values[plan.result].dtype}\n'
                f'effects: {"!io" if io else "pure"}\nstrategy: {strategy}\n'
                f'reason: {reason}')
    steps = plan.analyze()
    io = any(effect == '!io' for _, _, effect in steps)
    lines = ['input: [i32]']
    for i, (name, element, effect) in enumerate(steps, 1):
        lines.append(f'{i}. {name} -> [{element}] ({effect})')
    lines.extend(['result: int', 'effects: ' + ('!io' if io else 'pure'),
                  f'strategy: {strategy}'])
    if io:
        lines.append('reason: preserve trace output in stage order')
    return '\n'.join(lines)
