"""Forward integer facts on the successful path of the native i64 kernel."""
from typing import NamedTuple

from conditions import NEGATE, restrict
from frontend import Stage

MIN = -(2**63)
MAX = 2**63 - 1


class Step(NamedTuple):
    action: str
    interval: tuple[int, int] | None


class Proof(NamedTuple):
    steps: list[Step]
    bound: int
    may_fail: bool

    @property
    def limit(self):
        return MAX // max(1, self.bound)


def analyze_bounds(plan):
    plan.strategy('fused')
    domain = (-2**31, 2**31 - 1, frozenset())
    steps = []
    may_fail = False
    for stage in plan.stages:
        if domain is None:
            break
        lo, hi, _ = domain
        op, k = stage.op, stage.value
        if stage.kind == 'filter':
            passing = restrict(domain, op, k)
            if passing is None:
                action = 'never'
            elif restrict(domain, NEGATE[op], k) is None:
                action = 'always'
            else:
                action = 'test'
            domain = passing
        else:
            if op == '*':
                lo, hi = sorted((lo * k, hi * k))
            else:
                delta = k if op == '+' else -k
                lo, hi = lo + delta, hi + delta
            checked = lo < MIN or hi > MAX
            action = 'checked' if checked else 'safe'
            may_fail |= checked
            # Overflow exits to exact replay. Keep the successful interval
            # and conservatively forget any holes after arithmetic.
            lo, hi = max(MIN, lo), min(MAX, hi)
            domain = (lo, hi, frozenset()) if lo <= hi else None
        steps.append(Step(action, domain[:2] if domain else None))
    bound = max(abs(domain[0]), abs(domain[1])) if domain else 0
    return Proof(steps, bound, may_fail)


def explain_bounds(plan):
    proof = analyze_bounds(plan)
    yield 'native i64 (successful path):'
    for i, (action, interval) in enumerate(proof.steps, 1):
        span = f'[{interval[0]}, {interval[1]}]' if interval else 'empty'
        yield f'  stage {i}: {action} {span}'
    limit = f'n <= {proof.limit}' if proof.bound else 'all lengths'
    yield f'  unchecked sum: {limit}'


class Count(NamedTuple):
    weight: int
    tests: tuple[Stage, ...]

    def expression(self, *, python=False):
        if not self.weight:
            return '0'
        condition = ' and '.join(f'x {t.op} {t.value}' for t in self.tests)
        if not self.tests:
            count = 'len(data)'
        elif not python:
            count = f'count({condition})'
        elif len(self.tests) == 1 and self.tests[0].op == '==':
            count = f'data.count({self.tests[0].value})'
        else:
            count = f'sum(1 for x in data if {condition})'
        return count if self.weight == 1 else f'{count} * {self.weight}'


def constant_sum(plan, proof):
    """Recognize a constant contribution after pushdown, before codegen."""
    if proof.may_fail or proof.bound > MAX or not proof.steps:
        return None
    if proof.bound == 0:
        return Count(0, ())
    lo, hi = proof.steps[-1].interval
    if lo != hi:
        return None
    # Only input predicates can be evaluated directly on data.
    seen_map = False
    for stage in plan.stages:
        if stage.kind == 'map':
            seen_map = True
        elif seen_map:
            return None
    tests = []
    for stage, step in zip(plan.stages, proof.steps):
        if stage.kind != 'filter':
            break
        if step.action == 'test':
            tests.append(stage)
        left, right = step.interval
        if left == right:
            # A nonempty final domain proves later filters accept this value.
            return Count(lo, (Stage('filter', '==', left),))
    return Count(lo, tuple(tests))
