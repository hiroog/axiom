"""Parser and two lowering strategies for pure integer reductions."""
from dataclasses import dataclass
import re

HEADER = re.compile(r"""
    fn\s+[A-Za-z_]\w*\s*\(\s*(?P<arg>[A-Za-z_]\w*)\s*:\s*\[\s*i32\s*\]\s*\)
    \s*->\s*int\s*\{\s*(?P=arg)\s*
""", re.VERBOSE | re.ASCII)
STAGE = re.compile(r"""
    \.\s*(filter|map)\s*\(\s*([A-Za-z_]\w*)\s*=>\s*\2\s*
    (>=|<=|==|!=|>|<|\+|-|\*)\s*(-?[0-9]+)\s*\)\s*
""", re.VERBOSE | re.ASCII)
END = re.compile(r'\.\s*sum\s*\(\s*\)\s*\}\s*', re.ASCII)
OPS = {'filter': {'>', '>=', '<', '<=', '==', '!='}, 'map': {'+', '-', '*'}}


@dataclass(frozen=True)
class Reduction:
    stages: tuple[tuple[str, str, int], ...]


def parse_reduction(source):
    header = HEADER.match(source)
    if not header:
        raise ValueError('expected fn f(xs: [i32]) -> int { xs.sum() } or sort().take(k)')
    pos = header.end()
    stages = []
    while match := STAGE.match(source, pos):
        kind, _, op, digits = match.groups()
        if op not in OPS[kind]:
            raise ValueError(f'{kind}: unsupported operator {op}')
        if len(digits.lstrip('-')) > 10 or not -(2**31) <= int(digits) < 2**31:
            raise ValueError('expected an i32 literal (up to 10 digits)')
        stages.append((kind, op, int(digits)))
        pos = match.end()
    if not END.fullmatch(source, pos):
        raise ValueError(f'expected filter, map or final sum() at character {pos+1}')
    return Reduction(tuple(stages))


def lower(plan, mode):
    if mode not in ('auto', 'fused', 'staged'):
        raise ValueError('sum() supports auto, fused or staged')
    staged = mode == 'staged'
    lines = ['def main(data):']
    if not staged:
        lines.extend(['    total = 0', '    for x in data:'])
    for kind, op, value in plan.stages:
        if op not in OPS[kind] or type(value) is not int:
            raise ValueError('invalid stage')
        # Only whitelisted operators and normalized integers enter the code.
        expr = f'x {op} {value}'
        if staged:
            body = f'x for x in data if {expr}' if kind == 'filter' else f'{expr} for x in data'
            lines.append(f'    data = [{body}]')
        elif kind == 'filter':
            lines.extend([f'        if not ({expr}):', '            continue'])
        else:
            lines.append(f'        x = {expr}')
    if staged:
        lines.append('    return sum(data)')
    else:
        lines.extend(['        total += x', '    return total'])
    return '\n'.join(lines)
