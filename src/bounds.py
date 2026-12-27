"""Forward integer facts on the successful path of the native i64 kernel."""
from enum import IntEnum
from typing import NamedTuple

from src.conditions import NEGATE, restrict
from src.frontend import Stage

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


class Fit(IntEnum):
    SAFE = 0
    PARTIAL = 1
    OUTSIDE = 2
    INVALID = 3


def analyze_bounds(plan, *, endpoint=None, fit=None):
    if fit is None:
        from src._interval_fit import main as fit
    if endpoint is None:
        from src._endpoint import main as endpoint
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
                scale, offset = k, 0
            else:
                scale, offset = 1, k if op == '+' else -k
            # Compute both ends from the same input interval before clipping.
            lo, hi = (endpoint((lo, hi, scale, offset, 0)),
                      endpoint((lo, hi, scale, offset, 1)))
            status = Fit(fit((lo, hi, MIN, MAX)))
            if status == Fit.INVALID:
                raise ValueError('invalid interval in bounds analysis')
            checked = status != Fit.SAFE
            action = 'checked' if checked else 'safe'
            may_fail |= checked
            # Overflow exits to exact replay. Keep the successful interval
            # and conservatively forget any holes after arithmetic.
            if status == Fit.PARTIAL:
                lo, hi = max(MIN, lo), min(MAX, hi)
            domain = None if status == Fit.OUTSIDE else (lo, hi, frozenset())
        steps.append(Step(action, domain[:2] if domain else None))
    bound = max(abs(domain[0]), abs(domain[1])) if domain else 0
    return Proof(steps, bound, may_fail)


def explain_bounds(plan):
    proof = analyze_bounds(plan)
    yield 'native i64 (successful path):'
    for i, (action, interval) in enumerate(proof.steps, 1):
        span = f'[{interval[0]}, {interval[1]}]' if interval else 'empty'
        yield f'  stage {i}: {action} {span}'
        if action == 'checked':
            status = 'partial' if interval else 'outside'
            yield f'    interval_fit.ax: {status} before i64 clipping'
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


class Fact(IntEnum):
    MAY_OVERFLOW = 1
    TOO_WIDE = 2
    NO_STEPS = 3
    ZERO = 4
    VARIES = 5
    LATE_FILTER = 6
    SINGLE_INPUT = 7
    FILTERED = 8


class Choice(IntEnum):
    KEEP = 0
    RETURN_ZERO = 1
    USE_LENGTH = 2
    COUNT_VALUE = 3
    COUNT_MATCHES = 4


def count_decision(plan, proof, rule=None):
    """Collect independent facts; the generated component decides their priority."""
    if rule is None:
        from src._count_policy import main as rule
    final = proof.steps[-1].interval if proof.steps else None
    tests = []
    single = None
    mapped = late = False
    for i, stage in enumerate(plan.stages):
        if stage.kind == 'map':
            mapped = True
        elif mapped:
            late = True
        elif i < len(proof.steps):
            step = proof.steps[i]
            if step.action == 'test':
                tests.append(stage)
            if step.interval and step.interval[0] == step.interval[1]:
                single = step.interval[0]
    flags = (
        (Fact.MAY_OVERFLOW, proof.may_fail),
        (Fact.TOO_WIDE, proof.bound > MAX),
        (Fact.NO_STEPS, not proof.steps),
        (Fact.ZERO, proof.bound == 0),
        (Fact.VARIES, final and final[0] != final[1]),
        (Fact.LATE_FILTER, late),
        (Fact.SINGLE_INPUT, single is not None),
        (Fact.FILTERED, tests),
    )
    facts = tuple(tag.value for tag, present in flags if present)
    choice = Choice(rule(facts))
    if choice == Choice.KEEP:
        count = None
    elif choice == Choice.RETURN_ZERO:
        count = Count(0, ())
    elif choice == Choice.USE_LENGTH:
        count = Count(final[0], ())
    elif choice == Choice.COUNT_VALUE:
        count = Count(final[0], (Stage('filter', '==', single),))
    else:
        count = Count(final[0], tuple(tests))
    return choice, facts, count


def constant_sum(plan, proof, rule=None):
    return count_decision(plan, proof, rule)[2]
