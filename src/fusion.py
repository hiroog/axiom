"""Lower verified reductions to Python without reordering observable effects."""

from src.aggregate import affine_sum
from src.bounds import analyze_bounds, constant_sum
from src.conditions import render
from src.frontend import Graph
from src.pushdown import pushdown
from src.segments import combine_sums


def lower(plan, mode, *, count_rule=None, endpoint=None, fit=None):
    if isinstance(plan, Graph):
        return lower_graph(plan, mode)
    staged = plan.strategy(mode) == 'staged'
    lines = ['def main(data):']
    if not staged:
        plan = pushdown(plan)
        proof = analyze_bounds(plan, endpoint=endpoint, fit=fit)
        count = constant_sum(plan, proof, count_rule)
        if count is not None:
            return lines[0] + '\n    return ' + count.expression(python=True)
        if affine := affine_sum(plan, proof):
            return lines[0] + '\n' + affine.python()
        lines.extend(['    total = 0', '    for x in data:'])
    for stage in plan.stages:
        kind, op, value = stage.kind, stage.op, stage.value
        if kind == 'trace':
            lines.extend(['    for x in data:', '        print(decimal_integer(x), file=sys.stderr)'])
            continue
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


def lower_graph(graph, mode):
    if graph.strategy(mode) == 'fused':
        combined = combine_sums(graph)
        return combined.python() if combined else fuse_branches(graph)
    lines = ['def main(data):', '    v0 = data']
    live = graph.live()
    for i, node in enumerate(graph.values):
        if i == 0 or i not in live:
            continue
        if node.kind == 'literal':
            lines.append(f'    v{i} = {node.integer}')
            continue
        src = f'v{node.inputs[0]}'
        if node.kind == 'chars':
            expr = f'[ord(c) for c in {src}]'
        elif node.kind == 'classify':
            term = render(node, lambda _: 'x', mode != 'staged')
            expr = f'[{term} for x in {src}]'
        elif node.kind == 'collect':
            expr = src
        elif node.kind == 'histogram':
            lines.extend([f'    v{i} = [0] * {node.count}', f'    for x in {src}:',
                          f'        if 0 <= x < {node.count}: v{i}[x] += 1'])
            continue
        elif node.kind == 'trace':
            lines.extend([f'    for x in {src}:', '        print(decimal_integer(x), file=sys.stderr)'])
            expr = src
        elif node.kind in ('filter', 'map'):
            stage = node.stage
            stage.infer('int')
            term = f'x {stage.op} {stage.value}'
            expr = (f'[x for x in {src} if {term}]' if node.kind == 'filter'
                    else f'[{term} for x in {src}]')
        elif node.kind == 'if':
            expr = render(node, lambda j: f'v{j}', mode != 'staged')
        elif node.kind == 'take':
            expr = f'sorted({src})[:{node.count}]'
        elif node.kind == 'sum':
            expr = f'sum({src})'
        elif node.kind in ('+', '-', '*'):
            expr = f'{src} {node.kind} v{node.inputs[1]}'
        else:
            raise ValueError('invalid IR node')
        lines.append(f'    v{i} = {expr}')
    lines.append(f'    return v{graph.result}')
    return '\n'.join(lines)


def fuse_branches(graph):
    # Each live array maps to its current scalar and an optional validity flag.
    # A filter on one branch must not skip work on its siblings.
    live = graph.live()
    # Exact integer sums distribute over multiplication. When a sum of the
    # original array is already needed, use it for sum(map(x * k)) too.
    sums = {v.inputs[0]: i for i, v in enumerate(graph.values)
            if i in live and v.kind == 'sum'}
    products = {}
    for src, idx in sums.items():
        node = graph.values[src]
        if node.kind == 'map' and node.stage.op == '*' and node.inputs[0] in sums:
            products[idx] = (sums[node.inputs[0]], node.stage.value)

    # Count remaining users after the rewrite. Drop a map only if no other
    # branch consumes its elements. Use continue only before the first fork.
    users = [0] * len(graph.values)
    for i in reversed(range(len(graph.values))):
        if i not in live or i in products:
            continue
        node = graph.values[i]
        if node.kind in ('map', 'filter') and not users[i]:
            live.remove(i)
            continue
        for src in node.inputs:
            users[src] += 1
    common = {0}
    values = {0: ('x', None)}
    init, loop, finish = [], [], []
    for i, node in enumerate(graph.values):
        if i == 0 or i not in live:
            continue
        if i in products:
            continue
        if node.kind == 'literal':
            finish.append(f'v{i} = {node.integer}')
            continue
        if node.kind == 'if':
            expr = render(node, lambda j: f'v{j}')
            finish.append(f'v{i} = {expr}')
            continue
        if node.kind in ('+', '-', '*'):
            left, right = node.inputs
            finish.append(f'v{i} = v{left} {node.kind} v{right}')
            continue
        parent = node.inputs[0]
        if parent in common and users[parent] == 1:
            common.add(i)
        src, guard = values[parent]
        if node.kind == 'chars':
            stmt = f'v{i} = ord({src})'
            values[i] = (f'v{i}', guard)
        elif node.kind == 'classify':
            term = render(node, lambda _: src)
            stmt = f'v{i} = {term}'
            values[i] = (f'v{i}', guard)
        elif node.kind == 'collect':
            init.append(f'v{i} = []')
            stmt = f'v{i}.append({src})'
        elif node.kind == 'histogram':
            init.append(f'v{i} = [0] * {node.count}')
            check = f'0 <= {src} < {node.count}'
            guard = f'{guard} and {check}' if guard else check
            stmt = f'v{i}[{src}] += 1'
        elif node.kind == 'sum':
            init.append(f'v{i} = 0')
            stmt = f'v{i} += {src}'
        else:
            stage = node.stage
            stage.infer('int')
            term = f'{src} {stage.op} {stage.value}'
            if node.kind == 'filter':
                if i in common:
                    loop.append(f'if not ({term}): continue')
                    values[i] = (src, None)
                    continue
                cond = f'{guard} and {term}' if guard else term
                loop.append(f'ok{i} = {cond}')
                values[i] = (src, f'ok{i}')
                continue
            stmt = f'v{i} = {term}'
            values[i] = (f'v{i}', guard)
        loop.append(f'if {guard}: {stmt}' if guard else stmt)
    body = init + (['for x in data:'] + ['    ' + s for s in loop] if loop else [])
    # Parent maps always precede their children, even if sums were bound in
    # reverse order. Derive their totals in map order before scalar expressions.
    for idx in sorted(products, key=lambda i: graph.values[i].inputs[0]):
        base, factor = products[idx]
        body.append(f'v{idx} = v{base} * {factor}')
    body.extend(finish)
    body.append(f'return v{graph.result}')
    return 'def main(data):\n    ' + '\n    '.join(body)
