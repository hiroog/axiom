"""Lower verified reductions to Python without reordering observable effects."""


def lower(plan, mode):
    staged = plan.strategy(mode) == 'staged'
    lines = ['def main(data):']
    if not staged:
        lines.extend(['    total = 0', '    for x in data:'])
    for stage in plan.stages:
        kind, op, value = stage.kind, stage.op, stage.value
        if kind == 'trace':
            lines.extend(['    for x in data:', '        print(x, file=sys.stderr)'])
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
