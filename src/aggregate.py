"""Factor exact affine sums after input predicates have been pushed down."""
from typing import NamedTuple

from src.bounds import MAX
from src.frontend import Stage
from src.polynomial import MAX_BITS


class AffineSum(NamedTuple):
    tests: tuple[Stage, ...]
    scale: int
    offset: int
    input_bound: int

    def formula(self, total='total', size='matches'):
        terms = []
        if self.scale:
            terms.append(total if self.scale == 1 else f'{total} * {self.scale}')
        if self.offset:
            terms.append(size if self.offset == 1 else f'{size} * {self.offset}')
        return ' + '.join(terms) or '0'

    def python(self):
        if not self.tests:
            return '    return ' + self.formula('sum(data)', 'len(data)')
        lines = ['    total = 0']
        if self.offset:
            lines.append('    matches = 0')
        lines.append('    for x in data:')
        for t in self.tests:
            lines.append(f'        if not (x {t.op} {t.value}): continue')
        lines.append('        total += x')
        if self.offset:
            lines.append('        matches += 1')
        lines.append('    return ' + self.formula())
        return '\n'.join(lines)

    def native_limit(self):
        # Protect the raw sum, both products and their sum independently.
        size = max(self.input_bound, abs(self.scale)*self.input_bound + abs(self.offset), 1)
        return MAX // size


def affine_sum(plan, proof):
    """Use only input facts. Intervals after checked maps can omit replay inputs."""
    tests = []
    scale, offset, bound = 1, 0, 2**31
    mapped = False
    for i, stage in enumerate(plan.stages):
        if stage.kind == 'filter':
            if mapped or proof.steps[i].interval is None:
                return None
            bound = max(map(abs, proof.steps[i].interval))
            if proof.steps[i].action == 'test':
                tests.append(stage)
        elif stage.kind == 'map':
            mapped = True
            if stage.op == '*':
                scale *= stage.value
                offset *= stage.value
            else:
                offset += stage.value if stage.op == '+' else -stage.value
            if max(scale.bit_length(), offset.bit_length()) > MAX_BITS:
                return None
        else:
            return None
    if not mapped or not scale:
        return None
    return AffineSum(tuple(tests), scale, offset, bound)
