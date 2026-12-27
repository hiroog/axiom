"""Emit a fused reduction and a standalone C11 JSON driver."""
import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from src.aggregate import affine_sum
from src.bounds import MAX, analyze_bounds, constant_sum
from src.frontend import Graph, Reduction
from src.segments import Length, combine_sums
from src.pushdown import pushdown

OPS = {'+': 'add', '-': 'sub', '*': 'mul'}
CHUNK = 2**19
COLD_MIN = 2**23


def worker_policy(limit, chunk=CHUNK):
    # limit is the largest n for which any partition order is safe.
    return f"""#ifndef _OPENMP
#error "Use -fopenmp to compile this target"
#endif
#include <omp.h>

int axiom_workers(size_t n, int repeated) {{
    if (n < {2 * chunk} || n > {limit}ULL || omp_in_parallel()) return 1;
    if (!repeated && n < {COLD_MIN}) return 1;
    int cap = omp_get_max_threads();
    int cpus = omp_get_num_procs();
    if (cpus < cap) cap = cpus;
    if (omp_get_thread_limit() < cap) cap = omp_get_thread_limit();
    if (cap > 4) cap = 4;
    size_t chunks = n / {chunk};
    return chunks < (size_t)cap ? (int)chunks : cap;
}}
"""


def adaptive_loop(fast):
    # Only called for a proven-safe reduction. Keep all loop variants identical.
    runtime = Path(__file__).resolve().parents[1].joinpath('c_templates', 'native_learning.c').read_text(encoding='utf-8')
    helpers = runtime + """
#if defined(__GNUC__) && !defined(__clang__)
__attribute__((noinline, optimize("no-tree-vectorize")))
#endif
static int64_t plain_sum(const int32_t *data, size_t n, int64_t *out_matches) {
    int64_t matches = 0;
    int64_t total = 0;
""" + indent(fast) + """
    *out_matches = matches;
    return total;
}
"""
    dispatch = """if (n < 4096 || omp_in_parallel()) {
    axiom_last = 1;
    #pragma omp simd reduction(+:total)
""" + indent(fast) + """
} else {
    int cap = axiom_workers(n, 1);
    size_t bucket = 0;
    for (size_t m = n; m > 1; m >>= 1) ++bucket;
    AxiomHistory *h = &histories[bucket][cap - 1];
    int arm = choose_arm(h, cap);
    axiom_last = arm;
    double start = omp_get_wtime();
    if (arm == 0) {
        total = plain_sum(data, n, &matches);
    } else if (arm == 1) {
        #pragma omp simd reduction(+:total)
""" + indent(indent(fast)) + """
    } else {
        #pragma omp parallel for simd schedule(static) num_threads(arm) reduction(+:total)
""" + indent(indent(fast)) + """
    }
    observe(h, cap, arm, (omp_get_wtime() - start) / n);
}"""
    return helpers, dispatch


def element_body(plan, proof):
    body = []
    # A discarded element can contribute zero if every following map preserves
    # zero. This form lets the C compiler vectorize the common filter/multiply sum.
    mask_first = all(s.kind == 'filter' or s.op == '*' for s in plan.stages[1:])
    for index, (stage, step) in enumerate(zip(plan.stages, proof.steps)):
        literal = f'({stage.value}LL)'
        if stage.kind == 'filter':
            if step.action == 'never':
                body.append('continue;')
                break
            if step.action == 'always':
                continue
            if index == 0 and mask_first:
                body.append(f'x = (x {stage.op} {literal}) ? x : 0;')
            else:
                body.append(f'if (!(x {stage.op} {literal})) continue;')
            continue
        if step.action == 'safe':
            body.append(f'x = x {stage.op} {literal};')
        else:
            op = OPS[stage.op]
            body.append(f'if (__builtin_{op}_overflow(x, {literal}, &x)) return 0;')

    return body


def length_kernel(plan, learn, parallel):
    # Horner evaluation with checked signed results. No input array is needed.
    policy = worker_policy(0) if parallel else ''
    reset = ''
    if learn:
        policy += Path(__file__).resolve().parents[1].joinpath('c_templates', 'native_learning.c').read_text(encoding='utf-8')
        reset = '    axiom_last = -1; axiom_phase = "direct";\n'
    literals = ', '.join(f'({c}LL)' for c in plan.coefficients)
    return """#include <stdint.h>
#include <stddef.h>
#define AX_LENGTH
#define AX_ACCEPT(x) 1
""" + policy + """
static const int64_t ax_coeffs[] = {""" + literals + """};
int axiom_sum(const int32_t *data, size_t n, int64_t *out) {
    (void)data;
""" + reset + """    size_t i = sizeof(ax_coeffs) / sizeof(ax_coeffs[0]);
    int64_t result = ax_coeffs[--i];
    while (i) {
        if (__builtin_mul_overflow(result, n, &result)) return 0;
        if (__builtin_add_overflow(result, ax_coeffs[--i], &result)) return 0;
    }
    *out = result;
    return 1;
}
"""


def native_plan(plan):
    if isinstance(plan, Graph):
        combined = combine_sums(plan)
        reduced = combined.reduction() if combined else None
        if reduced is None:
            raise ValueError('native target requires one linear reduction; use --target python')
        return reduced
    return plan


def kernel(plan, mode='auto', *, parallel=False):
    plan = native_plan(plan)
    learn = mode == 'learn'
    if learn and not parallel:
        raise ValueError('native learn requires --parallel')
    if not isinstance(plan, (Reduction, Length)) or mode not in ('auto', 'fused', 'learn'):
        raise ValueError('native target requires sum() in auto, fused or parallel learn mode')
    if isinstance(plan, Length):
        return length_kernel(plan, learn, parallel)
    plan = pushdown(plan)
    proof = analyze_bounds(plan)
    bound, may_fail = proof.bound, proof.may_fail
    count = constant_sum(plan, proof)
    body = [] if count else element_body(plan, proof)

    def loop(add, steps=body, dtype='int64_t'):
        lines = ['for (size_t i = 0; i < n; ++i) {', f'    {dtype} x = data[i];']
        lines.extend('    ' + line for line in steps + [add])
        return '\n'.join(lines + ['}'])

    policy = ''
    affine = None if count or may_fail else affine_sum(plan, proof)
    # Keep the existing checked path when a product cannot be emitted as i64.
    if affine and affine.native_limit() < (4096 if learn else 1):
        affine = None
    needs_count = bool(affine and affine.tests and affine.offset)
    if count:
        # Only the number of matches is reduced. Scale once after dispatch.
        limit = MAX
        predicate = ' && '.join(f'(x {t.op} ({t.value}LL))' for t in count.tests)
        fast = loop(f'total += {predicate};') if predicate else ''
    else:
        limit = proof.limit
        if affine:
            limit = min(limit, affine.native_limit())
            tests = ' && '.join(f'(x {t.op} ({t.value}LL))' for t in affine.tests)
            if tests:
                checks = [f'int accept = {tests};']
                if needs_count:
                    checks.append('matches += accept;')
                fast = loop('total += accept ? x : 0;', checks, 'int32_t')
            else:
                fast = loop('total += x;', [])
        else:
            fast = loop('total += x;')
        checked = loop('if (__builtin_add_overflow(total, x, &total)) return 0;')
    if parallel:
        # A later multiply by zero can shrink the final bound even though
        # earlier operations may overflow. Never reorder such a pipeline.
        # Learning may sample smaller partitions than the conservative fixed policy.
        policy = worker_policy(0 if may_fail else limit, CHUNK // 4 if learn else CHUNK)
        if count and not count.tests:
            if learn:
                policy += Path(__file__).resolve().parents[1].joinpath('c_templates', 'native_learning.c').read_text(encoding='utf-8')
        elif learn:
            if may_fail or limit < 4096:
                raise ValueError('native learning needs at least 4096 provably safe elements')
            helpers, fast = adaptive_loop(fast)
            policy += helpers
        elif not may_fail and limit >= 2 * CHUNK:
            fast = ('static _Thread_local int repeated = 0;\n'
                    'int workers = axiom_workers(n, repeated);\n'
                    f'if (n >= {2 * CHUNK}) repeated = 1;\n'
                    'if (workers > 1) {\n'
                    '    #pragma omp parallel for simd schedule(static) '
                    'num_threads(workers) reduction(+:total)\n'
                    + indent(fast) + '\n} else {\n'
                    '    #pragma omp simd reduction(+:total)\n'
                    + indent(fast) + '\n}')
    if affine:
        if needs_count:
            fast = fast.replace('reduction(+:total)', 'reduction(+:total,matches)')
        # Both terms and all partial sums are within i64 for n <= limit.
        size = 'matches' if needs_count else '((int64_t)n)'
        fast += '\ntotal = ' + affine.formula('total', size) + ';'
    if needs_count or learn:
        fast = 'int64_t matches = 0;\n' + fast
    if count:
        code = ''
        if count.weight:
            code = 'if (n > INT64_MAX) return 0;\n'
            code += fast if count.tests else 'total = (int64_t)n;'
            if count.weight != 1:
                code += f'\nif (__builtin_mul_overflow(total, ({count.weight}LL), &total)) return 0;'
    elif bound == 0:
        code = fast
    elif bound > MAX:
        code = checked
    else:
        code = (f'if (n <= {limit}ULL) {{\n' + indent(fast)
                + '\n} else {\n' + indent(checked) + '\n}')
    if learn:
        code = 'axiom_last = -1;\naxiom_phase = "direct";\n' + code
    return '''#include <stdint.h>
#include <stddef.h>
''' + policy + '''
int axiom_sum(const int32_t *data, size_t n, int64_t *out) {
    int64_t total = 0;
''' + indent(code) + '''
    *out = total;
    return 1;
}
'''


def indent(code):
    return '\n'.join('    ' + line for line in code.splitlines())


def exact_replay(plan):
    """Translate the original pure stages, retaining every filter in order."""
    lines = []
    limbs = 2
    for stage in (() if isinstance(plan, Length) else plan.stages):
        if stage.kind == 'filter':
            lines.append(f'if (!(ax_cmp(x, {stage.value}LL) {stage.op} 0)) continue;')
        elif stage.op == '*':
            lines.append(f'ax_mul(&x, {stage.value}LL);')
            limbs += 2
        else:
            value = stage.value if stage.op == '+' else -stage.value
            lines.append(f'ax_add(&x, ax_small({value}LL, (uint32_t[2]){{0}}));')
            limbs += 2
    template = Path(__file__).resolve().parents[1].joinpath('c_templates', 'wide.c').read_text(encoding='utf-8')
    return template.replace('@ELEMENT_LIMBS@', str(limbs)).replace(
        '@STAGES@', indent(indent(indent('\n'.join(lines)))))


def emit_c(plan, mode='auto', *, parallel=False, use_profile=None):
    if isinstance(plan, Graph) and (plan.scalar or plan.unbounded):
        from src.scalar_native import emit_scalar
        return emit_scalar(plan, mode, parallel, use_profile=use_profile)
    if use_profile is not None:
        raise ValueError('--use-profile requires a native scalar function')
    plan = native_plan(plan)
    driver = Path(__file__).resolve().parents[1].joinpath('c_templates', 'driver.c').read_text(encoding='utf-8')
    source = kernel(plan, mode, parallel=parallel)
    if mode == 'learn':
        key = hashlib.sha256(source.encode()).hexdigest()
        profile = Path(__file__).resolve().parents[1].joinpath('c_templates', 'native_profile.c').read_text(encoding='utf-8')
        source = ('#define _POSIX_C_SOURCE 200809L\n' + source
                  + f'\n#define AXIOM_KERNEL_ID "{key}"\n' + profile)
    if not parallel and not isinstance(plan, Length):
        optimized = pushdown(plan)
        count = constant_sum(optimized, analyze_bounds(optimized))
        if count:
            accept = ' && '.join(f'((x) {t.op} ({t.value}LL))' for t in count.tests)
            source += f'\nstatic const int64_t ax_coeffs[] = {{0LL, ({count.weight}LL)}};\n'
            source += f'#define AX_ACCEPT(x) ({accept or "1"})\n'
        else:
            source += '\n#define AX_BLOCK 16384\n'
    return source + '\n' + exact_replay(plan) + '\n' + driver


def build_native(code, output, *, parallel=False):
    target = Path(output).absolute()
    if target.exists() or target.is_symlink():
        raise ValueError(f'output already exists: {target}')
    with TemporaryDirectory(dir=target.parent) as directory:
        binary = Path(directory) / 'program'
        flags = ['-fopenmp'] if parallel else []
        libs = ['-lgmp'] if code.startswith('#define AX_GMP 1\n') else []
        result = subprocess.run(['cc', '-std=c11', '-O3', *flags, '-x', 'c', '-', *libs, '-o', str(binary)],
                                input=code, text=True, env=dict(os.environ, TMPDIR=directory))
        if result.returncode:
            raise ValueError('C compilation failed')
        # Install only a complete binary, without replacing existing files.
        os.link(binary, target)
