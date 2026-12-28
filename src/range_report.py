"""Describe Python range dispatch without compiling or executing the input."""
from src.conditions import scalar_lowering
from src.ranges import (_analyze, _fusion_plan, _guaranteed_matches, _length_test, _scan_cost,
                        _selections, _short_paths, _windows)


def _length(source, n):
    start, stop = (b.offset + (n if b.dynamic else 0) for b in source.bounds)
    return len(range(start, stop, source.stride))


def _estimate(cost):
    return (f'Estimated cost: {cost.formula} for formulas, {cost.per_item} per scanned item. '
            f'Scan limit: {cost.limit} items (rounded down, capped at 128).')


def _proof(source, terms, stop, budget):
    matches = _guaranteed_matches(source, terms, budget)
    return (f'{stop} matches needed including skipped items. '
            f'Guaranteed minimum over {budget} source items: {matches}.')


def range_report(graph, n=None):
    if not graph.scalar:
        raise ValueError('--explain and --input require an i32 range function')
    if n is not None and not -(2**31) <= n < 2**31:
        raise ValueError('--input must fit signed i32')
    graph, _, _ = scalar_lowering(graph)
    arrays, totals, terms = _analyze(graph)
    windows = _windows(graph, arrays)
    selections = _selections(graph, arrays)
    sources = {i: graph.values[i] for i in sorted(arrays) if graph.values[i].kind == 'range'}
    if not sources:
        raise ValueError('--explain and --input require a live range')
    rows = ['Automatic range plan']
    if n is not None:
        rows.append(f'Input: {n} (preview only)')
    for i, source in sources.items():
        a, b = (bound.render('n') for bound in source.bounds)
        description = f'Range %{i}: range({a}, {b}, {source.stride})'
        if n is not None:
            description += f' -> {_length(source, n)} items before filtering'
        rows.append(description)

    fusion = _fusion_plan(graph, arrays, terms, windows)
    if fusion:
        src = next(iter(fusion.ops.values()))[0]
        source = sources[next(iter(terms[src])).base]
        count = len(fusion.ops)
        branches = fusion.branches or {src: windows.get(src, (src, 0, None))}
        rows.append(f'One fused loop can share the range across {count} aggregations.')
        if fusion.branches:
            roots = {root for root, _, _ in branches.values()}
            rows.append(f'Branches: {len(branches)}. Independent filter positions: {len(roots)}.')
        rows.append(_estimate(fusion.cost))
        start, end = source.bounds
        budget = fusion.cost.limit - (0 if fusion.branches else 1)
        bounded = True
        for branch, (_, _, stop) in branches.items():
            if stop is None:
                rows.append(f'Range %{branch}: no take limit.')
                bounded = False
            else:
                rows.append(f'Range slice %{branch}: ' + _proof(source, terms[branch], stop, budget))
                if stop > _guaranteed_matches(source, terms[branch], budget):
                    bounded = False
        if fusion.test is None:
            if bounded:
                rows.append('Stop when all slices are full or the source ends.')
            elif start.dynamic == end.dynamic:
                rows.append(f'Fixed source length: {_length(source, 0)} items.')
            rows.append('Selected: fused loop for every input')
        else:
            limit = fusion.cost.limit
            guard = fusion.test.replace('data', 'n')
            rows.append(f'Early completion is not guaranteed. Use a fused loop for {guard} '
                        f'(up to {limit} source items), otherwise use range formulas.')
            if n is not None:
                choice = 'fused loop' if _length(source, n) <= limit else 'range formulas'
                rows.append('Selected: ' + choice)
        return '\n'.join(rows)

    # These guards are ordered exactly as in the generated function.
    paths = list(_short_paths(graph, totals, terms, windows))
    choice = None
    for source, limit, action, maps in paths:
        if action == 'zero':
            label = 'return zero'
            rows.append(f'Up to {limit} source items: skipping {limit} leaves no values.')
        elif action == 'prefix table':
            label = 'precomputed sum'
            rows.append(f'Up to {limit} source items: fixed start and stride allow a precomputed sum.')
        else:
            src, poly = totals[graph.result]
            rows.append(_estimate(_scan_cost(graph, terms[src], poly, maps)))
            label = 'sequential scan'
            if action == 'bounded staged':
                rows.append('Early stop: ' + _proof(source, terms[src], windows[src][2], limit - 1))
                rows.append('Scan until take is satisfied or the source ends.')
            else:
                guard = _length_test(source, limit).replace('data', 'n')
                rows.append(f'Scan for {guard} (up to {limit} source items), otherwise use range formulas.')
            if maps:
                rows.append('Scan arithmetic after slicing: ' + ' then '.join(maps))
        if choice is None and (action == 'bounded staged' or
                               (n is not None and _length(source, n) <= limit)):
            choice = label
    if not paths:
        used = {src for src, _ in (*totals.values(), *selections.values())}
        if len(sources) > 1:
            rows.append('Different source ranges prevent a single shared scan.')
        if not any(terms[src] for src in used):
            rows.append('Filters have an empty intersection.')
        elif selections and all(len(poly) == 1 for _, poly in selections.values()):
            rows.append('Constant selections need a length check only.')
        elif not selections and all(len(poly) == 1 for _, poly in totals.values()):
            rows.append('Counts and constant sums need only the number of retained items.')
        elif all(len(terms[src]) <= 1 for src in used):
            rows.append('A single progression allows direct indexing or summation.')
        elif selections:
            rows.append('Rank selection uses prefix counts and binary search.')
        else:
            rows.append('Combine the filtered arithmetic progressions without scanning.')
    if paths and paths[-1][2] in ('prefix table', 'zero'):
        rows.append('Otherwise use range formulas.')
    if choice or n is not None or not paths:
        prefix = 'Otherwise: ' if n is None and choice and len(paths) > 1 else 'Selected: '
        rows.append(prefix + (choice or 'range formulas'))
    return '\n'.join(rows)
