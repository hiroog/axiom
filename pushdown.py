"""Move comparisons on affine expressions to the original i32 input."""
from conditions import OPS, restrict
from frontend import Reduction, Stage

INPUT = (-2**31, 2**31 - 1, frozenset())
NEVER = Stage('filter', '<', INPUT[0])
FLIP = {'<': '>', '>': '<', '<=': '>=', '>=': '<=', '==': '==', '!=': '!='}


def inverse(a, b, op, k):
    """Solve a*x+b op k over integers. None means every input passes."""
    if a == 0:
        return None if OPS[op](b, k) else NEVER
    target = k - b
    if a < 0:
        a, target, op = -a, -target, FLIP[op]
    q, remainder = divmod(target, a)
    if remainder:
        if op in ('==', '!='):
            return NEVER if op == '==' else None
        if op in ('<', '>='):
            q += 1
    # Fold thresholds outside i32 before emitting literals into C.
    if q < INPUT[0] or q > INPUT[1]:
        return None if OPS[op](0, q) else NEVER
    return Stage('filter', op, q)


def pushdown(plan):
    plan.strategy('fused')
    last = max((i for i, s in enumerate(plan.stages) if s.kind == 'filter'), default=-1)
    if last <= 0 or all(s.kind == 'filter' for s in plan.stages[:last]):
        return plan
    a, b = 1, 0
    filters, maps = [], []
    domain = INPUT
    for stage in plan.stages[:last + 1]:
        op, k = stage.op, stage.value
        if stage.kind == 'map':
            maps.append(stage)
            if op == '*':
                a, b = a * k, b * k
            else:
                b += k if op == '+' else -k
            continue
        test = inverse(a, b, op, k) if maps else stage
        if test is None:
            continue
        domain = restrict(domain, test.op, test.value)
        if domain is None:
            return Reduction((NEVER,))
        filters.append(test)
    return Reduction(tuple(filters + maps) + plan.stages[last + 1:])


def explain_pushdown(plan):
    if plan.stages == (NEVER,):
        return 'input filter: never'
    tests = [f'x {s.op} {s.value}' for s in plan.stages if s.kind == 'filter']
    return 'input filter: ' + (' and '.join(tests) or 'always')
