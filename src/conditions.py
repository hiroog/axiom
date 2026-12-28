"""Pure integer conditionals. Variables are slots in the enclosing IR node."""
import operator
import re
from dataclasses import replace
from fractions import Fraction
from math import ceil, floor

from src.identities import Expansion, TooLarge

OPS = {'<': operator.lt, '<=': operator.le, '>': operator.gt,
       '>=': operator.ge, '==': operator.eq, '!=': operator.ne}
FLIP = {'<': '>', '>': '<', '<=': '>=', '>=': '<=', '==': '==', '!=': '!='}
NEGATE = {'<': '>=', '>=': '<', '>': '<=', '<=': '>', '==': '!=', '!=': '=='}
CHAR = r"'(?:[^'\\\r\n]|\\[nrtvf0'\\])'"
NUMBER = rf"(?:-?[0-9]+|{CHAR})"
ESCAPES = {'n': '\n', 'r': '\r', 't': '\t', 'v': '\v', 'f': '\f',
           '0': '\0', "'": "'", '\\': '\\'}
IF = re.compile(r'if\s+([A-Za-z_]\w*)\s*(<=|>=|==|!=|<|>)\s*(' + NUMBER + r'|[A-Za-z_]\w*)\s*\{\s*', re.ASCII)
ATOM = re.compile(r'([A-Za-z_]\w*|' + NUMBER + r')\s*', re.ASCII)
BINARY = re.compile(r'([+*-])\s*', re.ASCII)
END = re.compile(r'\}\s*', re.ASCII)
ELSE = re.compile(r'else\b\s*', re.ASCII)
BEGIN = re.compile(r'\{\s*', re.ASCII)
MIN, MAX = -(2**31), 2**31-1


def literal(token):
    if token.startswith("'"):
        c = token[1:-1]
        value = ord(ESCAPES[c[1]] if c.startswith('\\') else c)
        if 0xD800 <= value <= 0xDFFF:
            raise ValueError('invalid Unicode character')
        return value
    if len(token.lstrip('-')) > 10 or not MIN <= int(token) <= MAX:
        raise ValueError('conditional literal must fit i32')
    return int(token)


def parse_token_if(peek, take, fail, resolve, nodes, priority):
    """Read a conditional after its first 'if' from the body token stream."""
    slots = {}

    def slot(token):
        if token.kind not in ('identifier', 'keyword'):
            fail('expected a name', token)
        try:
            idx = resolve(token.text)
        except ValueError as error:
            fail(str(error), token)
        if nodes[idx].dtype not in ('int', 'i32'):
            fail('if requires integer values', token)
        return slots.setdefault(idx, len(slots))

    def number(token):
        digits = token.text
        if digits == '-':
            value = take()
            if value.kind != 'integer' or token.end != value.start:
                fail('expected digits after minus', token)
            digits += value.text
        elif token.kind not in ('integer', 'character'):
            fail('expected integer or character literal', token)
        try:
            return literal(digits)
        except ValueError as error:
            fail(str(error), token)

    def atom():
        token = take()
        if token.kind in ('identifier', 'keyword'):
            return ('ref', slot(token))
        return ('lit', number(token))

    def branch(depth):
        if depth > 48:
            fail('conditional nesting exceeds 48')
        if peek() == 'if' and peek(2) in OPS:
            take('if')
            return condition(depth)
        left = atom()
        if priority.get(peek(), 0) > 0:
            return (take().text, left, atom())
        return left

    def condition(depth):
        if depth > 48:
            fail('conditional nesting exceeds 48')
        idx = slot(take())
        op = take()
        if op.text not in OPS:
            fail('expected comparison', op)
        rhs = atom()
        k = rhs[1] if rhs[0] == 'lit' else rhs
        take('{')
        yes = branch(depth+1)
        take('}')
        take('else')
        if peek() == 'if':
            take('if')
            no = condition(depth+1)
        else:
            take('{')
            no = branch(depth+1)
            take('}')
        return ('if', idx, op.text, k, yes, no)

    tree = condition(0)
    return tree, tuple(slots)


def parse_if(source, pos, resolve, nodes):
    slots = {}

    def slot(name):
        idx = resolve(name)
        if nodes[idx].dtype not in ('int', 'i32'):
            raise ValueError('if requires integer values')
        return slots.setdefault(idx, len(slots))

    def need(pattern, at, expected):
        match = pattern.match(source, at)
        if not match:
            raise ValueError(f'expected {expected} at character {at+1}')
        return match

    def atom(at):
        m = need(ATOM, at, 'integer or name')
        if m[1][0] in "'-0123456789":
            return ('lit', literal(m[1])), m.end()
        return ('ref', slot(m[1])), m.end()

    def expr(at, depth):
        if depth > 48:
            raise ValueError('conditional nesting exceeds 48')
        cond = IF.match(source, at)
        if cond:
            idx, op = slot(cond[1]), cond[2]
            rhs = cond[3]
            k = literal(rhs) if rhs[0] in "'-0123456789" else ('ref', slot(rhs))
            yes, at = expr(cond.end(), depth+1)
            at = need(END, at, '}').end()
            at = need(ELSE, at, 'else').end()
            if IF.match(source, at):
                no, at = expr(at, depth+1)
            else:
                at = need(BEGIN, at, '{').end()
                no, at = expr(at, depth+1)
                at = need(END, at, '}').end()
            return ('if', idx, op, k, yes, no), at
        left, at = atom(at)
        if op := BINARY.match(source, at):
            right, at = atom(op.end())
            return (op[1], left, right), at
        return left, at

    tree, pos = expr(pos, 0)
    return tree, tuple(slots), pos


def _slot_forms(inputs, forms, ranges):
    """A missing form is an opaque value, identified only by its own IR ID."""
    if forms and any(v in forms for v in inputs):
        result = []
        for v in inputs:
            terms = _operand_form(v, ranges, forms).copy()
            bias = terms.pop((), 0)
            result.append((terms, bias))
        return tuple(result)
    return ()


def canonical_condition(tree, inputs, ranges=None, forms=None):
    """Normalize equivalent integer tests independently of branch visit order."""
    ordered = tuple(sorted(set(inputs)))
    positions = {value: i for i, value in enumerate(ordered)}
    slots = tuple(positions[value] for value in inputs)

    def visit(t):
        kind = t[0]
        if kind == 'ref':
            return ('ref', slots[t[1]])
        if kind == 'lit':
            return t
        if kind != 'if':
            return (kind, visit(t[1]), visit(t[2]))
        _, left, op, right, yes, no = t
        left = slots[left]
        if isinstance(right, tuple):
            other = slots[right[1]]
            if left > other:
                left, other = other, left
                op = FLIP[op]
            right = ('ref', other)
        if op in ('>=', '>', '!='):
            op = NEGATE[op]
            yes, no = no, yes
        # Keep the literal representable even when the tested int is unbounded.
        if op == '<=' and isinstance(right, int) and right < MAX:
            op, right = '<', right + 1
        return ('if', left, op, right, visit(yes), visit(no))

    normalized = visit(tree)
    _, left, _, right, yes, no = normalized
    facts = {}
    if ranges:
        facts = {i: ranges[v] for i, v in enumerate(ordered)
                 if v in ranges and ranges[v] != UNKNOWN}
    relations = _slot_forms(ordered, forms, ranges)
    if (not facts and not relations and yes[0] != 'if' and no[0] != 'if' and yes != no
            and right != ('ref', left)):
        return normalized, ordered

    # Caller facts apply only to this copy of the inlined expression.
    reduced = _analyze(normalized, facts, relations=relations)[0]
    if reduced == normalized:
        return normalized, ordered

    def references(t):
        if t[0] == 'ref':
            yield t[1]
        elif t[0] == 'if':
            yield t[1]
            if isinstance(t[3], tuple):
                yield t[3][1]
            yield from references(t[4])
            yield from references(t[5])
        elif t[0] != 'lit':
            yield from references(t[1])
            yield from references(t[2])

    # A discarded branch may have been the only reader of an input.
    live = sorted(set(references(reduced)))
    slots = {old: new for new, old in enumerate(live)}
    return visit(reduced), tuple(ordered[i] for i in live)


def restrict(domain, op, k):
    """Intersect a closed integer interval with one fact, preserving holes."""
    lo, hi, excluded = domain
    if op in ('>', '>=', '=='):
        lo = max(lo, k + (op == '>'))
    if op in ('<', '<=', '=='):
        hi = min(hi, k - (op == '<'))
    if op == '!=':
        excluded = excluded | {k}
    while lo in excluded:
        lo += 1
    while hi in excluded:
        hi -= 1
    return (lo, hi, excluded) if lo <= hi else None


def _link(le, left, right):
    """Close <= after adding one edge. Only predecessors of left can gain paths."""
    targets = le.get(right, frozenset()) | {right}
    le.setdefault(left, frozenset())
    for source, reachable in le.items():
        if source == left or left in reachable:
            le[source] = reachable | targets


def _assume(order, left, op, right):
    """Return a branch-local order or None if a required distinction collapses."""
    le, distinct = order
    le = le.copy()
    if op in ('<', '<=', '=='):
        _link(le, left, right)
    if op in ('>', '>=', '=='):
        _link(le, right, left)
    if op in ('<', '>', '!='):
        distinct = distinct + ((left, right),)
    # Mutual reachability forces equality. A strict comparison is <= plus !=.
    for a, b in distinct:
        if a == b or (b in le.get(a, ()) and a in le.get(b, ())):
            return None
    return le, distinct


UNKNOWN = (-float('inf'), float('inf'), frozenset())
I32 = (MIN, MAX, frozenset())


def _propagate(facts, order):
    """Narrow both ends along <= edges. Never mutate the parent branch."""
    if not order or not facts:
        return facts
    le, distinct = order
    strict = {frozenset(pair) for pair in distinct}
    edges = [(a, b, int(frozenset((a, b)) in strict))
             for a, targets in le.items() for b in targets if a != b]
    result = facts.copy()
    # A bounded number of passes suffices for simple paths. Stopping early
    # with wider intervals is safe even when exclusions need more passes.
    for _ in range(len(le) + 1):
        changed = False
        for a, b, gap in edges:
            left, right = result.get(a, UNKNOWN), result.get(b, UNKNOWN)
            upper = restrict(left, '<=', right[1] - gap)
            lower = restrict(right, '>=', left[0] + gap)
            if upper is None or lower is None:
                return None
            if upper != left or lower != right:
                result[a], result[b] = upper, lower
                changed = True
        if not changed:
            break
    return result


def _arithmetic(op, left, right, *, square=False):
    a, b, _ = left
    c, d, _ = right
    if op == '+':
        lo, hi = a + c, b + d
    elif op == '-':
        lo, hi = a - d, b - c
    elif square:
        # The operands are the same value, not just equal intervals.
        lo = 0 if a <= 0 <= b else min(a*a, b*b)
        hi = max(a*a, b*b)
    else:
        # Zero times an open endpoint must not introduce a floating NaN.
        products = [x * y if x and y else 0 for x in (a, b) for y in (c, d)]
        lo, hi = min(products), max(products)
    # Bound compiler work on repeated squaring. Runtime int stays exact.
    if any(isinstance(x, int) and x.bit_length() > 256 for x in (lo, hi)):
        return UNKNOWN
    return lo, hi, frozenset()


def _integer_extremum(quadratic, linear):
    """Extremum of a*t*t + b*t on integers, for nonzero a."""
    # Completing the square puts the vertex at -b/(2*a). Check both
    # adjacent integers with exact arithmetic, including for negative a.
    k = -linear // (2 * quadratic)
    first = k * (quadratic * k + linear)
    second = (k + 1) * (quadratic * (k + 1) + linear)
    return min(first, second) if quadratic > 0 else max(first, second)


def _multivariate_range(left, right, constant):
    """Complete squares exactly in a quadratic with up to eight variables."""
    terms = {k: left.get(k, 0) - right.get(k, 0) for k in left.keys() | right.keys()}
    terms = {k: v for k, v in terms.items() if v}
    if any(len(k) > 2 for k in terms):
        return UNKNOWN
    variables = sorted({v for k in terms for v in k})
    n = len(variables)
    if n > 8:
        return UNKNOWN

    # Upper triangle of the symmetric form on (x0, ..., xn-1, 1).
    # Cross and linear terms occur twice in the full matrix.
    index = {v: i for i, v in enumerate(variables)}
    matrix = [[Fraction(0)] * (n+1) for _ in range(n+1)]
    matrix[n][n] = Fraction(constant)
    for key, coefficient in terms.items():
        i = index[key[0]]
        j = index[key[1]] if len(key) == 2 else n
        matrix[i][j] = Fraction(coefficient, 1 if i == j else 2)

    sign = 0
    for i in range(n):
        row = matrix[i]
        pivot = row[i]
        if not pivot:
            # A surviving linear or cross term makes this direction unbounded.
            if any(row[i+1:]):
                return UNKNOWN
            continue
        if sign * pivot < 0:
            return UNKNOWN
        sign = 1 if pivot > 0 else -1
        # Remove pivot * (xi + sum(row[j]*xj)/pivot)^2.
        for j in range(i+1, n+1):
            if row[j]:
                ratio = row[j] / pivot
                for k in range(j, n+1):
                    matrix[j][k] -= ratio * row[k]

    bound = matrix[n][n]
    if sign > 0:
        return ceil(bound), UNKNOWN[1], frozenset()
    if sign < 0:
        return UNKNOWN[0], floor(bound), frozenset()
    return constant, constant, frozenset()


def _coupled_range(left, right, constant, pair):
    """Bound a bivariate quadratic by completing the square in both orders."""
    x, y = pair
    a = left.get((x, x), 0) - right.get((x, x), 0)
    b = left.get(pair, 0) - right.get(pair, 0)
    c = left.get((y, y), 0) - right.get((y, y), 0)
    d = left.get((x,), 0) - right.get((x,), 0)
    e = left.get((y,), 0) - right.get((y,), 0)
    supported = {(x,), (y,), (x, x), pair, (y, y)}
    for key in (left.keys() | right.keys()) - supported:
        if left.get(key, 0) != right.get(key, 0):
            return _multivariate_range(left, right, constant)

    # For P = axﾂｲ + bxy + cyﾂｲ + dx + ey + f,
    # 4aP = (2ax + by + d)ﾂｲ + (4ac-bﾂｲ)yﾂｲ + (4ae-2bd)y + 4af-dﾂｲ.
    # The cross coefficient is nonzero, so det >= 0 implies a,c != 0.
    det = 4*a*c - b*b
    if det < 0:
        return UNKNOWN

    def residual(pivot, linear, other):
        slope = 4*pivot*other - 2*b*linear
        if not det and slope:
            return None
        minimum = _integer_extremum(det, slope) if det else 0
        return minimum + 4*pivot*constant - linear*linear

    first = residual(a, d, e)
    second = residual(c, e, d)
    if first is None or second is None:
        return UNKNOWN
    # Dropping a square gives a lower bound on the scaled polynomial.
    # Divide with outward-safe integer rounding, reversing for negative pivots.
    if a > 0:
        lower = max(-((-first) // (4*a)), -((-second) // (4*c)))
        return lower, UNKNOWN[1], frozenset()
    upper = min(first // (4*a), second // (4*c))
    return UNKNOWN[0], upper, frozenset()


def _difference_range(left, right):
    """Bound left - right after cancellation of shared monomials."""
    a, x = left
    b, y = right
    bound = x - y
    positive = negative = False
    for key in a.keys() | b.keys():
        coefficient = a.get(key, 0) - b.get(key, 0)
        if not coefficient:
            continue
        if len(key) == 1:
            square = key * 2
            quadratic = a.get(square, 0) - b.get(square, 0)
            if not quadratic:
                return UNKNOWN
            # The matching square sets the direction below. Here we only
            # adjust the bound from zero to the extremum of the pair.
            bound += _integer_extremum(quadratic, coefficient)
            continue
        if len(key) == 2 and key[0] != key[1]:
            return _coupled_range(a, b, x - y, key)
        # Monomial IDs are sorted. Each factor must occur an even number
        # of times, so x*x*y*y qualifies but x*x*x*y does not.
        if key[::2] != key[1::2]:
            return UNKNOWN
        positive |= coefficient > 0
        negative |= coefficient < 0
        if positive and negative:
            return UNKNOWN
    lo = UNKNOWN[0] if negative else bound
    hi = UNKNOWN[1] if positive else bound
    return lo, hi, frozenset()


def _narrow(facts, order, idx, cmp, k):
    """Apply one comparison to branch-local intervals and ordering facts."""
    if isinstance(k, tuple):
        assumed = _assume(order or ({}, ()), idx, cmp, k[1])
        if assumed is None:
            return None
        narrowed = _propagate(facts, assumed)
    else:
        value = restrict(facts.get(idx, UNKNOWN), cmp, k)
        if value is None:
            return None
        assumed = order
        narrowed = _propagate({**facts, idx: value}, order)
    return (narrowed, assumed) if narrowed is not None else None

def _analyze(tree, facts, order=None, relations=()):
    """Return a simplified expression and a conservative range of its result."""
    if tree[0] == 'ref':
        return tree, facts.get(tree[1], UNKNOWN)
    if tree[0] == 'lit':
        return tree, (tree[1], tree[1], frozenset())
    if tree[0] != 'if':
        op, a, b = tree
        return tree, _arithmetic(op, _analyze(a, facts)[1], _analyze(b, facts)[1],
                                 square=op == '*' and a == b)
    _, idx, op, k, yes, no = tree

    difference = UNKNOWN
    if relations:
        rhs = relations[k[1]] if isinstance(k, tuple) else ({}, k)
        difference = _difference_range(relations[idx], rhs)

    def branch(cmp):
        if difference != UNKNOWN and restrict(difference, cmp, 0) is None:
            return None
        return _narrow(facts, order, idx, cmp, k)

    positive, negative = branch(op), branch(NEGATE[op])
    if positive is None and negative is None:
        # The enclosing path was already impossible.
        return tree, UNKNOWN
    if positive is None:
        return _analyze(no, *negative, relations=relations)
    if negative is None:
        return _analyze(yes, *positive, relations=relations)
    a, x = _analyze(yes, *positive, relations=relations)
    b, y = _analyze(no, *negative, relations=relations)
    merged = min(x[0], y[0]), max(x[1], y[1]), x[2] & y[2]
    return (a if a == b else ('if', idx, op, k, a, b)), merged


def simplify(tree, facts):
    return _analyze(tree, facts)[0]


def _operand_form(i, ranges, forms):
    lo, hi, _ = ranges.get(i, UNKNOWN)
    if lo == hi and isinstance(lo, int):
        return {(): lo} if lo else {}
    return forms.get(i, {(i,): 1})


def _record_form(i, op, a, b, ranges, forms):
    """Expand monomials keyed by sorted IR IDs. The empty key is constant."""
    left = _operand_form(a, ranges, forms)
    right = _operand_form(b, ranges, forms)
    try:
        terms = Expansion().combine(left, op, right)
    except TooLarge:
        # Never use a partial expansion. Later operations can still refer to i.
        return
    if (len(terms) - (() in terms) <= 8
            and all(c.bit_length() <= 256 for c in terms.values())):
        forms[i] = terms


def analyze_scalar_node(i, node, ranges, forms):
    """Extend a caller-local range table in value order."""
    if node.kind == 'literal':
        ranges[i] = node.integer, node.integer, frozenset()
    elif node.kind == 'if':
        facts = {j: ranges[v] for j, v in enumerate(node.inputs) if v in ranges}
        relations = _slot_forms(node.inputs, forms, ranges)
        tree, ranges[i] = _analyze(node.condition, facts, relations=relations)
        return tree
    elif node.kind in ('+', '-', '*'):
        a, b = node.inputs
        ranges[i] = _arithmetic(node.kind, ranges.get(a, UNKNOWN), ranges.get(b, UNKNOWN),
                                square=node.kind == '*' and a == b)
        if forms is not None:
            _record_form(i, node.kind, a, b, ranges, forms)


def _square_forest(left, right):
    """Recognize a signed sum of positive multiples of (u-v)^2."""
    balance = {}
    edges = []
    sign = 0
    for key in sorted(left.keys() | right.keys()):
        c = left.get(key, 0) - right.get(key, 0)
        if not c:
            continue
        if len(key) != 2:
            return None
        a, b = key
        # Each row of the symmetric coefficient matrix must sum to zero.
        balance[a] = balance.get(a, 0) + c
        balance[b] = balance.get(b, 0) + c
        if a != b:
            if sign * c > 0:
                return None
            sign = 1 if c < 0 else -1
            edges.append((a, b))
    if not sign or len(balance) > 8 or any(balance.values()):
        return None

    # Equalities along a spanning forest imply every omitted cycle edge.
    groups = {v: v for v in balance}
    tests = []
    for a, b in edges:
        x, y = groups[a], groups[b]
        if x != y:
            tests.append((a, b))
            groups = {v: x if g == y else g for v, g in groups.items()}
    return sign, tests, groups


def _equal_branch(t, inputs, groups, forms, slot):
    """Substitute equal IDs only on the path where every forest edge holds."""
    def polynomial(expr):
        if expr[0] == 'lit':
            return {(): expr[1]} if expr[1] else {}
        if expr[0] == 'ref':
            v = inputs[expr[1]]
            return forms.get(v, {(v,): 1})
        return Expansion().combine(polynomial(expr[1]), expr[0], polynomial(expr[2]))

    try:
        original = polynomial(t)
    except TooLarge:
        return None
    reduced = {}
    for factors, coefficient in original.items():
        key = tuple(sorted(groups.get(v, v) for v in factors))
        reduced[key] = reduced.get(key, 0) + coefficient
    reduced = {k: c for k, c in reduced.items() if c}
    if reduced == original or any(not MIN <= c <= MAX for c in reduced.values()):
        return None
    variables = {v for key in reduced for v in key}
    if not variables:
        return ('lit', reduced.get((), 0))
    if len(variables) != 1:
        return None

    # Univariate after substitution. Horner's rule leaves only an atom
    # on each right edge, so native lowering can reuse one accumulator.
    v, = variables
    ref = ('ref', slot(v))
    degree = max(map(len, reduced))
    leading = reduced[(v,) * degree]
    if degree == 2 and len(reduced) == 1 and leading > 1:
        return ('*', ('*', ref, ref), ('lit', leading))
    result = ref if leading == 1 else ('*', ref, ('lit', leading))
    for power in reversed(range(degree)):
        if power < degree - 1:
            result = ('*', result, ref)
        coefficient = reduced.get((v,) * power, 0)
        if coefficient:
            result = ('+', result, ('lit', coefficient))
    return result


def _prune_result(tree, inputs, groups, facts, order):
    """Keep undecided tests and prune their children with separate path facts."""
    if tree[0] != 'if':
        return tree
    _, i, op, rhs, yes, no = tree
    a = inputs[i]
    right = rhs
    if isinstance(rhs, tuple):
        b = inputs[rhs[1]]
        if groups.get(a, a) == groups.get(b, b):
            branch = yes if OPS[op](0, 0) else no
            return _prune_result(branch, inputs, groups, facts, order)
        right = ('ref', b)

    positive = _narrow(facts, order, a, op, right)
    negative = _narrow(facts, order, a, NEGATE[op], right)
    if positive is None:
        return _prune_result(no, inputs, groups, facts, order)
    if negative is None:
        return _prune_result(yes, inputs, groups, facts, order)

    left = _prune_result(yes, inputs, groups, *positive)
    right = _prune_result(no, inputs, groups, *negative)
    if left == right:
        return left
    if left is yes and right is no:
        return tree
    return ('if', i, op, rhs, left, right)


def _select_result(expr, inputs, groups, values, shared, order=None, facts=None):
    """Follow original IR, never a copy specialized for a different use site."""
    for _ in range(8):
        if expr[0] != 'ref':
            break
        value = inputs[expr[1]]
        if value in shared:
            break  # Another consumer still needs the original computation.
        producer = values[value]
        if producer.kind != 'if':
            break
        branch = _prune_result(producer.condition, producer.inputs, groups, facts or {}, order)
        if branch is producer.condition:
            break
        # Bound the number of residual tests copied into each use site.
        if branch[0] == 'if' and sum(1 for _ in tests(branch)) > 8:
            break
        expr, inputs = branch, producer.inputs
    return expr, inputs


def _lower_comparison(node, tree, ranges, forms, values, shared):
    if tree[0] != 'if':
        return None
    slots = {}

    def slot(v):
        return slots.setdefault(v, len(slots))

    def remap(t, inputs):
        if t[0] == 'ref':
            return ('ref', slot(inputs[t[1]]))
        if t[0] == 'lit':
            return t
        if t[0] == 'if':
            _, i, op, rhs, yes, no = t
            if isinstance(rhs, tuple):
                rhs = remap(rhs, inputs)
            return ('if', slot(inputs[i]), op, rhs, remap(yes, inputs), remap(no, inputs))
        return (t[0], remap(t[1], inputs), remap(t[2], inputs))

    def lower_paths():
        # Carry graph IDs, not caller-local slots, across inlined helpers.
        if not any(values[v].kind == 'if' for v in node.inputs):
            return None
        changed = False

        def visit(t, facts, order):
            nonlocal changed
            if t[0] != 'if':
                selected, inputs = _select_result(t, node.inputs, {}, values, shared, order, facts)
                changed |= selected is not t
                return remap(selected, inputs)
            _, idx, cmp, right, then, otherwise = t
            left = node.inputs[idx]
            if isinstance(right, tuple):
                right = ('ref', node.inputs[right[1]])
            positive = _narrow(facts, order, left, cmp, right)
            negative = _narrow(facts, order, left, NEGATE[cmp], right)
            if positive is None:
                return visit(otherwise, facts, order)
            if negative is None:
                return visit(then, facts, order)
            if isinstance(right, tuple):
                right = ('ref', slot(right[1]))
            return ('if', slot(left), cmp, right,
                    visit(then, *positive), visit(otherwise, *negative))

        facts = {v: ranges[v] for v in node.inputs if v in ranges and ranges[v] != UNKNOWN}
        result = visit(tree, facts, None)
        return replace(node, inputs=tuple(slots), condition=result) if changed else None

    _, i, op, rhs, yes, no = tree
    if yes[0] == 'if' or no[0] == 'if':
        return lower_paths()
    left = _operand_form(node.inputs[i], ranges, forms)
    if isinstance(rhs, tuple):
        right = _operand_form(node.inputs[rhs[1]], ranges, forms)
    elif rhs == 0 or (rhs == 1 and op == '<'):
        # Small helpers canonicalize integer <= 0 to < 1.
        if rhs == 1:
            op = '<='
        right = {}
    else:
        return lower_paths()
    proof = _square_forest(left, right)
    if proof:
        sign, tests, groups = proof
        # The difference is either zero or has the proven strict sign.
        if OPS[op](0, 0) == OPS[op](sign, 0):
            return None
        if not OPS[op](0, 0):
            yes, no = no, yes
        op = '=='
    elif isinstance(rhs, tuple) and op in ('==', '!='):
        a, b = node.inputs[i], node.inputs[rhs[1]]
        if op == '!=':
            op, yes, no = '==', no, yes
        tests = [(a, b)]
        groups = {b: a}
    else:
        return lower_paths()

    positive = None if proof else _assume(({}, ()), a, op, b)
    selected, inputs = _select_result(yes, node.inputs, groups, values, shared, positive)
    result = None
    if selected[0] != 'if':
        result = _equal_branch(selected, inputs, groups, forms, slot)
    other, other_inputs = no, node.inputs
    if not proof:
        negative = _assume(({}, ()), a, NEGATE[op], b)
        other, other_inputs = _select_result(no, node.inputs, {}, values, shared, negative)
    if not proof and result is None and selected is yes and other is no:
        return None
    if result is None:
        result = remap(selected, inputs)
    fallback = remap(other, other_inputs)
    if result == fallback:
        return replace(node, inputs=tuple(slots), condition=result)
    for a, b in reversed(tests):
        result = ('if', slot(a), op, ('ref', slot(b)), result, fallback)
    return replace(node, inputs=tuple(slots), condition=result)


def scalar_analysis(graph):
    return _scalar_pass(graph, False)[1:]


def scalar_lowering(graph):
    """Rewrite dependencies before liveness, leaving the staged graph intact."""
    return _scalar_pass(graph, graph.unbounded)


def _scalar_pass(graph, lower):
    """Carry joined ranges and bounded polynomial forms across scalar IR nodes."""
    ranges = {0: I32} if graph.scalar else {}
    trees = {}
    replacements = {}
    shared = set()
    if lower:
        seen = set()
        for consumer in graph.values:
            for v in consumer.inputs:
                if v in seen:
                    shared.add(v)
                seen.add(v)
    forms = {} if any(n.kind == 'if' for n in graph.values) else None
    for i, node in enumerate(graph.values):
        tree = analyze_scalar_node(i, node, ranges, forms)
        if tree is not None:
            if lower and (new := _lower_comparison(node, tree, ranges, forms, graph.values, shared)):
                replacements[i] = new
                tree = new.condition
            trees[i] = tree
    if replacements:
        values = list(graph.values)
        for i, node in replacements.items():
            values[i] = node
        graph = replace(graph, values=tuple(values))
    return graph, trees, ranges


def render(node, term, optimize=True, *, input_i32=False, tree=None):
    facts = {j: (MIN, MAX, frozenset()) for j, i in enumerate(node.inputs) if input_i32 and i == 0}
    if node.kind == 'classify':
        facts[0] = (MIN, MAX, frozenset())
    if tree is None:
        tree = simplify(node.condition, facts) if optimize else node.condition

    def visit(t):
        op = t[0]
        if op == 'ref':
            return term(node.inputs[t[1]])
        if op == 'lit':
            return str(t[1])
        if op == 'if':
            _, idx, cmp, k, yes, no = t
            rhs = term(node.inputs[k[1]]) if isinstance(k, tuple) else str(k)
            test = f'{term(node.inputs[idx])} {cmp} {rhs}'
            return f'({visit(yes)} if {test} else {visit(no)})'
        return f'({visit(t[1])} {op} {visit(t[2])})'

    return visit(tree)


def tests(tree):
    if tree[0] == 'if':
        _, idx, op, k, yes, no = tree
        yield idx, op, k
        yield from tests(yes)
        yield from tests(no)


def polynomial_at(node, at, values, arithmetic):
    """Use the original tree. The caller split the domain at every input test."""
    def visit(t):
        op = t[0]
        if op == 'lit':
            return (Fraction(t[1]),)
        if op == 'ref':
            return values[node.inputs[t[1]]]
        if op == 'if':
            _, idx, cmp, k, yes, no = t
            return visit(yes if OPS[cmp](at, k) else no)
        return arithmetic(visit(t[1]), op, visit(t[2]))
    return visit(node.condition)
