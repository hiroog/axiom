"""Lower exact scalar IR to C. GMP is needed only for this backend."""
import hashlib
from pathlib import Path

from src._interval_fit import main as interval_fit
from src.conditions import FLIP, UNKNOWN, scalar_lowering

ARITH = {'+': 'add', '-': 'sub', '*': 'mul'}


def width(domain):
    lo, hi, _ = domain
    if isinstance(lo, int) and isinstance(hi, int):
        for bits in (32, 64):
            limit = 1 << (bits - 1)
            if interval_fit((lo, hi, -limit, limit - 1)) == 0:
                return bits
    return None


def emit_scalar(graph, mode, parallel, *, use_profile=None):
    if mode not in ('auto', 'learn') or parallel:
        raise ValueError('native scalar functions require auto or learn mode without --parallel')
    graph, trees, domains = scalar_lowering(graph)
    live = graph.live()
    exact, dynamic = _body(graph, trees, domains, live, fast=False)
    fast = _body(graph, trees, domains, live, fast=True)[0] if dynamic else ''
    driver = Path(__file__).resolve().parents[1].joinpath('c_templates', 'scalar_driver.c').read_text(encoding='utf-8')
    driver = driver.replace('/* BODY */', exact).replace('/* FAST */', fast)

    def render(learn, dispatch='run_path(input, 0);'):
        return (f'#define AX_GMP 1\n#define ARITY {graph.arity}\n#define INPUT_I32 {int(graph.scalar)}\n'
                f'#define TRY_I64 {int(dynamic)}\n#define ADAPTIVE {int(learn)}\n'
                + driver.replace('/* DEFAULT_DISPATCH */', dispatch))

    if use_profile is not None:
        if mode != 'auto' or not dynamic:
            raise ValueError('--use-profile requires auto mode with dynamic scalar arithmetic')
        from src.scalar_feedback import read_choices, dispatch_code
        # Reproduce the v0.39 trainer identity, before adding the profile I/O code.
        key = hashlib.sha256(render(True).encode()).hexdigest()
        return render(False, dispatch_code(*read_choices(use_profile, key)))

    source = render(mode == 'learn')
    if dynamic and mode == 'learn':
        profile = Path(__file__).resolve().parents[1].joinpath('c_templates', 'native_profile.c').read_text(encoding='utf-8')
        key = hashlib.sha256(source.encode()).hexdigest()
        source = source.replace('/* PROFILE */', f'#define AXIOM_KERNEL_ID "{key}"\n' + profile)
    return source


def endpoint_body(graph):
    """Share the checked scalar lowering with the in-process endpoint ABI."""
    if not graph.unbounded or graph.arity != 5:
        raise ValueError('expected five int parameters')
    graph, trees, domains = scalar_lowering(graph)
    return _body(graph, trees, domains, graph.live(), fast=True, direct=True)[0]


def _body(graph, trees, domains, live, *, fast, direct=False):
    lines = []
    dynamic = False
    widths = {}
    cleanup = []

    def put(code, depth=1):
        lines.append('    ' * depth + code)

    def operand(i):
        return f'v{i}', widths[i]

    def compare(a, op, b):
        x, wx = a
        y, wy = b
        if fast or (wx and wy):
            return f'{x} {op} {y}'
        if wx:
            return compare(b, FLIP[op], a)
        cmp = 'mpz_cmp_si' if wy else 'mpz_cmp'
        return f'{cmp}({x}, {y}) {op} 0'

    def assign(src, depth):
        x, bits = src
        if fast:
            put(f'{dest} = (int{size or 64}_t)({x});', depth)
        elif size:
            # A selected branch result fits the join even if its source
            # has a wider range outside this branch.
            value = x if bits else f'mpz_get_si({x})'
            put(f'{dest} = (int{size}_t)({value});', depth)
        else:
            setter = 'mpz_set_si' if bits else 'mpz_set'
            put(f'{setter}({dest}, {x});', depth)

    def arithmetic(a, op, b, depth):
        x, wx = a
        y, wy = b
        if size and wx and wy:
            # Widen BEFORE operating. A narrow result alone proves nothing
            # about either operand (for example, a huge value times zero).
            cast = f'(int{max(size, wx, wy)}_t)'
            assign((f'{cast}({x}) {op} {cast}({y})', size), depth)
            return
        nonlocal dynamic
        dynamic = True
        if fast:
            # The builtin checks representability in the destination type.
            put(f'if (__builtin_{ARITH[op]}_overflow({x}, {y}, &{dest})) return 0;', depth)
            return
        args = []
        for (value, bits), tmp in zip((a, b), ('left', 'right')):
            if bits:
                put(f'mpz_set_si({tmp}, {value});', depth)
            args.append(tmp if bits else value)
        target = 'left' if size else dest
        put(f'mpz_{ARITH[op]}({target}, {args[0]}, {args[1]});', depth)
        if size:
            assign((target, None), depth)

    def atom(t):
        return operand(node.inputs[t[1]]) if t[0] == 'ref' else (f'({t[1]}L)', 32)

    def emit_tree(t, depth):
        if t[0] == 'if':
            _, slot, op, k, yes, no = t
            rhs = atom(k) if isinstance(k, tuple) else (f'({k}L)', 32)
            test = compare(operand(node.inputs[slot]), op, rhs)
            put(f'if ({test}) {{', depth)
            emit_tree(yes, depth + 1)
            put('} else {', depth)
            emit_tree(no, depth + 1)
            put('}', depth)
        elif t[0] in ARITH and t[1][0] in ARITH:
            emit_tree(t[1], depth)
            arithmetic((dest, size), t[0], atom(t[2]), depth)
        elif t[0] in ARITH:
            arithmetic(atom(t[1]), t[0], atom(t[2]), depth)
        else:
            assign(atom(t), depth)

    def needs_accumulator(t):
        if t[0] == 'if':
            return needs_accumulator(t[4]) or needs_accumulator(t[5])
        return t[0] in ARITH and t[1][0] in ARITH

    for i, node in enumerate(graph.values):
        if i not in live:
            continue
        dest = f'v{i}'
        # A bounded final result need not bound Horner intermediates.
        # Use GMP on the exact path and checked i64 on the fast path.
        wide = node.kind == 'if' and needs_accumulator(trees[i])
        size = widths[i] = None if wide else width(domains.get(i, UNKNOWN))
        if i < graph.arity and not size and not fast:
            put(f'mpz_srcptr {dest} = input[{i}];')
            continue
        if fast or size:
            put(f'int{size or 64}_t {dest};')
        else:
            put(f'mpz_t {dest};')
            put(f'mpz_init({dest});')
            cleanup.append(dest)
        if i < graph.arity:
            if direct:
                put(f'{dest} = input[{i}];')
            elif fast:
                if not size:
                    put(f'if (!mpz_fits_slong_p(input[{i}])) return -1;')
                put(f'{dest} = mpz_get_si(input[{i}]);')
            else:
                assign((f'input[{i}]', None), 1)
        elif node.kind == 'literal':
            assign((f'({node.integer}L)', 32), 1)
        elif node.kind == 'if':
            emit_tree(trees[i], 1)
        elif node.kind in ARITH:
            a, b = node.inputs
            arithmetic(operand(a), node.kind, operand(b), 1)
        else:
            raise ValueError('native scalar target supports comparisons and +, -, * only')
    result, bits = operand(graph.result)
    if fast:
        put(f'*answer = {result};')
        put('return 1;')
    elif bits:
        put(f'printf("%ld\\n", (long){result});')
    else:
        put(f'mpz_out_str(stdout, 10, {result});')
        put("putchar('\\n');")
    for name in cleanup:
        put(f'mpz_clear({name});')
    return '\n'.join(lines), dynamic
