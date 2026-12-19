"""Parse Axiom's two pipeline forms and infer stage types and observable effects."""
from dataclasses import dataclass
import re

HEADER = re.compile(r"""
    fn\s+[A-Za-z_]\w*\s*\(\s*(?P<arg>[A-Za-z_]\w*)\s*:\s*\[\s*i32\s*\]\s*\)
    \s*(?:->\s*(?P<result>int|i32|\[\s*i32\s*\]))?\s*(?P<io>!io)?\s*
    \{\s*(?P=arg)\s*
""", re.VERBOSE | re.ASCII)
TAKE = re.compile(r'\.\s*sort\s*\(\s*\)\s*\.\s*take\s*\(\s*([0-9]+)\s*\)\s*\}', re.ASCII)
STAGE = re.compile(r"""
    \.\s*(filter|map)\s*\(\s*([A-Za-z_]\w*)\s*=>\s*\2\s*
    (>=|<=|==|!=|>|<|\+|-|\*)\s*(-?[0-9]+)\s*\)\s*
""", re.VERBOSE | re.ASCII)
TRACE = re.compile(r'\.\s*trace\s*\(\s*\)\s*', re.ASCII)
END = re.compile(r'\.\s*sum\s*\(\s*\)\s*\}', re.ASCII)
COMPARISONS = {'>', '>=', '<', '<=', '==', '!='}
ARITHMETIC = {'+', '-', '*'}


@dataclass(frozen=True)
class Stage:
    kind: str
    op: str = ''
    value: int = 0

    def infer(self, element):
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


def parse(source):
    source = source.strip()
    header = HEADER.match(source)
    if not header:
        raise ValueError('expected fn f(xs: [i32]) { xs... }')
    pos = header.end()
    take = TAKE.fullmatch(source, pos)
    if take:
        digits = take[1].lstrip('0') or '0'
        if len(digits) > 10 or int(digits) >= 2**31:
            raise ValueError('take の件数は 0〜2147483647 です')
        plan = int(digits)
        result = '[i32]'
    else:
        stages = []
        while not END.fullmatch(source, pos):
            if match := TRACE.match(source, pos):
                stages.append(Stage('trace'))
            elif match := STAGE.match(source, pos):
                kind, _, op, digits = match.groups()
                if len(digits.lstrip('-')) > 10:
                    raise ValueError('expected an i32 literal (up to 10 digits)')
                stages.append(Stage(kind, op, int(digits)))
            else:
                raise ValueError(f'expected filter, map, trace or final sum() at character {pos+1}')
            pos = match.end()
        plan = Reduction(tuple(stages))
        steps = plan.analyze()
        if any(effect == '!io' for _, _, effect in steps) and not header['io']:
            raise ValueError('trace() requires !io before the function body')
        result = 'int'
    declared = header['result']
    if declared and ''.join(declared.split()) != result:
        raise ValueError(f'declared {declared}, inferred {result}')
    return plan


def explain(plan, mode):
    if isinstance(plan, int):
        if mode not in ('auto', 'sort', 'heap', 'learn'):
            raise ValueError('sort().take() supports auto, sort, heap or learn')
        return f'input: [i32]\nresult: [i32]\neffects: pure\nselection: {mode}'
    strategy = plan.strategy(mode)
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
