"""Pure integer conditionals. Variables are slots in the enclosing IR node."""
import operator
import re
from fractions import Fraction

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


def simplify(tree, facts):
    if tree[0] != 'if':
        return tree
    _, idx, op, k, yes, no = tree
    if isinstance(k, tuple):
        # Track the sign of the difference using one key for both operand orders.
        other = k[1]
        if idx == other:
            return simplify(yes if OPS[op](0, 0) else no, facts)
        key = (min(idx, other), max(idx, other))
        relation = op if idx < other else FLIP[op]
        domain = facts.get(key, (-1, 1, frozenset()))
        threshold = 0
    else:
        key, relation, threshold = idx, op, k
        domain = facts.get(key, (-float('inf'), float('inf'), frozenset()))
    positive = restrict(domain, relation, threshold)
    negative = restrict(domain, NEGATE[relation], threshold)
    if positive is None:
        return simplify(no, facts)
    if negative is None:
        return simplify(yes, facts)
    a = simplify(yes, {**facts, key: positive})
    b = simplify(no, {**facts, key: negative})
    return a if a == b else ('if', idx, op, k, a, b)


def render(node, term, optimize=True, *, input_i32=False):
    facts = {j: (MIN, MAX, frozenset()) for j, i in enumerate(node.inputs) if input_i32 and i == 0}
    if node.kind == 'classify':
        facts[0] = (MIN, MAX, frozenset())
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
