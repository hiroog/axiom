"""Parse Axiom's two pipeline forms and infer stage types and observable effects."""
from collections import defaultdict
from dataclasses import dataclass
import re

from ranges import Bound, RANGE, endpoint
from polynomial import Expression, MAP, parse_map

HEADER = re.compile(r"""
    fn\s+[A-Za-z_]\w*\s*\(\s*(?P<arg>[A-Za-z_]\w*)\s*:\s*(?P<input>\[\s*i32\s*\]|i32)\s*\)
    \s*(?:->\s*(?P<result>int|i32|\[\s*i32\s*\]))?\s*(?P<io>!io)?\s*
    \{\s*
""", re.VERBOSE | re.ASCII)
TAKE = re.compile(r'\.\s*sort\s*\(\s*\)\s*\.\s*take\s*\(\s*([0-9]+)\s*\)\s*', re.ASCII)
STAGE = re.compile(r"""
    \.\s*(filter|map)\s*\(\s*([A-Za-z_]\w*)\s*=>\s*\2\s*
    (>=|<=|==|!=|>|<|\+|-|\*)\s*(-?[0-9]+)\s*\)\s*
""", re.VERBOSE | re.ASCII)
TRACE = re.compile(r'\.\s*trace\s*\(\s*\)\s*', re.ASCII)
END = re.compile(r'\.\s*sum\s*\(\s*\)\s*', re.ASCII)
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


IDENT = re.compile(r'[A-Za-z_]\w*\s*', re.ASCII)
LET = re.compile(r'let\s+([A-Za-z_]\w*)\s*=\s*', re.ASCII)
BINARY = re.compile(r'([+*-])\s*([A-Za-z_]\w*)\s*', re.ASCII)


@dataclass(frozen=True)
class Value:
    kind: str
    dtype: str
    inputs: tuple[int, ...] = ()
    stage: Stage | None = None
    count: int = 0
    bounds: tuple[Bound, ...] = ()


@dataclass(frozen=True)
class Graph:
    values: tuple[Value, ...]
    names: tuple[tuple[str, int], ...]
    result: int

    @property
    def scalar(self):
        return self.values[0].dtype == 'i32'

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
        if self.scalar:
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
        if self.scalar:
            if mode not in ('auto', 'staged'):
                raise ValueError('range sums support auto or staged')
            return 'closed-form' if mode == 'auto' else 'staged'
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
        labels = defaultdict(list)
        for name, idx in self.names:
            labels[idx].append(name)
        rows = []
        for i, node in enumerate(self.values):
            args = [f'%{idx}' for idx in node.inputs]
            if node.bounds:
                args = [bound.render('%0') for bound in node.bounds]
            if node.stage and node.stage.polynomial:
                args.append(node.stage.polynomial.text)
            elif node.stage and node.stage.op:
                args.append(f'x {node.stage.op} {node.stage.value}')
            if node.kind == 'take':
                args.append(str(node.count))
            label = ', '.join(labels[i])
            note = ' !io' if node.kind == 'trace' else ''
            if i not in live:
                note += ' [dead]'
            rows.append(f'%{i} = {node.kind}({", ".join(args)}) : {node.dtype}{note}'
                        + (f'  # {label}' if label else ''))
        return '\n'.join(rows + [f'return %{self.result}'])


def parse_ir(source):
    source = source.strip()
    header = HEADER.match(source)
    if not header:
        raise ValueError('expected fn f(xs: [i32]) { xs... }')
    scalar = header['input'] == 'i32'
    nodes = [Value('input', 'i32' if scalar else '[i32]')]
    names = {header['arg']: 0}
    pos = header.end()

    def resolve(name):
        if name not in names:
            raise ValueError(f'undefined name: {name}')
        return names[name]

    def append(node):
        nodes.append(node)
        return len(nodes) - 1

    stage_number = 0
    while True:
        start = pos
        binding = LET.match(source, pos)
        if binding:
            name = binding[1]
            if name in names or name == 'let':
                raise ValueError(f'duplicate or reserved name: {name}')
            pos = binding.end()
        if scalar and (match := RANGE.match(source, pos)):
            bounds = tuple(endpoint(part, resolve) for part in match.groups())
            inputs = (0,) if any(b.dynamic for b in bounds) else ()
            current = append(Value('range', '[int]', inputs, bounds=bounds))
            pos = match.end()
        else:
            ident = IDENT.match(source, pos)
            if not ident:
                raise ValueError(f'expected an expression at character {pos+1}')
            current = resolve(ident[0].strip())
            pos = ident.end()
        while source.startswith('.', pos):
            dtype = nodes[current].dtype
            if not dtype.startswith('['):
                raise ValueError('array operation on scalar int')
            if scalar and (match := MAP.match(source, pos)):
                poly, pos = parse_map(source, match)
                stage = Stage('map', polynomial=poly)
                current = append(Value('map', '[int]', (current,), stage))
                continue
            if match := END.match(source, pos):
                current = append(Value('sum', 'int', (current,)))
            elif match := TAKE.match(source, pos):
                digits = match[1].lstrip('0') or '0'
                if len(digits) > 10 or int(digits) >= 2**31:
                    raise ValueError('take の件数は 0〜2147483647 です')
                if current != 0:
                    raise ValueError('sort().take() requires the input array')
                current = append(Value('take', '[i32]', (current,), count=int(digits)))
            else:
                if match := TRACE.match(source, pos):
                    if not header['io']:
                        raise ValueError('trace() requires !io before the function body')
                    stage = Stage('trace')
                elif match := STAGE.match(source, pos):
                    kind, _, op, digits = match.groups()
                    if len(digits.lstrip('-')) > 10:
                        raise ValueError('expected an i32 literal (up to 10 digits)')
                    stage = Stage(kind, op, int(digits))
                else:
                    raise ValueError(f'unknown or malformed operation at character {pos+1}')
                if scalar and stage.kind != 'map':
                    raise ValueError('range sums support only arithmetic map stages')
                stage_number += 1
                try:
                    element, _ = stage.infer(dtype[1:-1])
                except ValueError as error:
                    raise ValueError(f'stage {stage_number}: {error}') from error
                current = append(Value(stage.kind, f'[{element}]', (current,), stage))
            pos = match.end()
        if match := BINARY.match(source, pos):
            right = resolve(match[2])
            if nodes[current].dtype != 'int' or nodes[right].dtype != 'int':
                raise ValueError('scalar arithmetic requires two int values')
            current = append(Value(match[1], 'int', (current, right)))
            pos = match.end()
        if not binding:
            break
        names[name] = current
        if source.startswith(';', pos):
            pos += 1
            while pos < len(source) and source[pos].isspace():
                pos += 1
        elif not source[start:pos].rstrip(' \t\r').endswith('\n'):
            raise ValueError('expected newline or semicolon after let')

    if source[pos:] != '}':
        raise ValueError(f'unexpected token at character {pos+1}')
    result = nodes[current].dtype
    if result != 'int' and nodes[current].kind != 'take':
        raise ValueError('expected a final sum() or sort().take(k)')
    declared = header['result']
    if declared and ''.join(declared.split()) != result:
        raise ValueError(f'declared {declared}, inferred {result}')
    return Graph(tuple(nodes), tuple(names.items()), current)


def parse(source):
    return parse_ir(source).optimize()


def explain(plan, mode):
    if isinstance(plan, int):
        if mode not in ('auto', 'sort', 'heap', 'learn'):
            raise ValueError('sort().take() supports auto, sort, heap or learn')
        return f'input: [i32]\nresult: [i32]\neffects: pure\nselection: {mode}'
    strategy = plan.strategy(mode)
    if isinstance(plan, Graph) and plan.scalar:
        return f'input: i32\nresult: int\neffects: pure\nstrategy: {strategy}'
    if isinstance(plan, Graph):
        io = any(v.kind == 'trace' for v in plan.values)
        reason = ('share element computations across sums' if strategy == 'fused'
                  else 'preserve stage order')
        return (f'input: [i32]\nresult: {plan.values[plan.result].dtype}\n'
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
