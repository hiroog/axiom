// Exact replay for pure reductions when axiom_sum cannot return an i64.
// Sign and magnitude, least-significant base-10^9 limb first.
#include <limits.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#define AX_BASE UINT64_C(1000000000)

typedef struct {
    uint32_t *d;
    size_t len;
    int sign;
} ax_wide;

// Input, map and filter constants have magnitude <= 2^31, including -INT32_MIN.
static ax_wide ax_small(int64_t v, uint32_t *d) {
    uint64_t n = (uint64_t)(v < 0 ? -v : v);
    d[0] = n % AX_BASE;
    d[1] = n / AX_BASE;
    return (ax_wide){d, d[1] ? 2 : n != 0, (v > 0) - (v < 0)};
}

static int ax_mag(ax_wide a, ax_wide b) {
    if (a.len != b.len) return a.len > b.len ? 1 : -1;
    for (size_t i = a.len; i-- > 0;)
        if (a.d[i] != b.d[i]) return a.d[i] > b.d[i] ? 1 : -1;
    return 0;
}

static inline int ax_cmp(ax_wide a, int64_t v) {
    uint32_t d[2];
    ax_wide b = ax_small(v, d);
    if (a.sign != b.sign) return a.sign > b.sign ? 1 : -1;
    return a.sign * ax_mag(a, b);
}

// The destination may alias either magnitude. Read each limb before writing it.
static void ax_add(ax_wide *out, ax_wide b) {
    ax_wide a = *out;
    if (ax_mag(a, b) < 0) {
        ax_wide tmp = a;
        a = b;
        b = tmp;
    }
    int64_t carry = 0;
    for (size_t i = 0; i < a.len; ++i) {
        int64_t y = i < b.len ? b.d[i] : 0;
        int64_t v = (int64_t)a.d[i] + (a.sign == b.sign ? y : -y) + carry;
        carry = (v >= (int64_t)AX_BASE) - (v < 0);
        out->d[i] = (uint32_t)(v - carry * (int64_t)AX_BASE);
    }
    out->len = a.len;
    if (carry > 0) out->d[out->len++] = 1;
    while (out->len && !out->d[out->len - 1]) --out->len;
    out->sign = out->len ? a.sign : 0;
}

static inline void ax_mul(ax_wide *a, int64_t k) {
    if (!k) { a->len = 0; a->sign = 0; return; }
    if (k < 0) { a->sign = -a->sign; k = -k; }
    uint64_t carry = 0;
    for (size_t i = 0; i < a->len; ++i) {
        // v < 10^9 * 2^31, even for the most negative i32 multiplier.
        uint64_t v = (uint64_t)a->d[i] * (uint64_t)k + carry;
        a->d[i] = v % AX_BASE;
        carry = v / AX_BASE;
    }
    while (carry) {
        a->d[a->len++] = carry % AX_BASE;
        carry /= AX_BASE;
    }
}

static void ax_print(ax_wide total) {
    if (total.sign < 0) putchar('-');
    if (total.len == 0) putchar('0');
    else {
        printf("%" PRIu32, total.d[total.len - 1]);
        for (size_t i = total.len - 1; i-- > 0;)
            printf("%09" PRIu32, total.d[i]);
    }
    putchar('\n');
}

// The magnitude of INT64_MIN must be computed in unsigned arithmetic.
static ax_wide ax_i64(int64_t value, uint32_t *d) {
    uint64_t mag = value < 0 ? UINT64_C(0) - (uint64_t)value : (uint64_t)value;
    size_t len = 0;
    while (mag) {
        d[len++] = mag % AX_BASE;
        mag /= AX_BASE;
    }
    return (ax_wide){d, len, (value > 0) - (value < 0)};
}

#ifdef AX_ACCEPT
// A fixed contribution needs only a counter while validating the record.
typedef struct {
    size_t seen, matches;
} ax_record;

static int ax_push(ax_record *s, int32_t x) {
    if (s->seen == SIZE_MAX) return 0;
    ++s->seen;
    s->matches += AX_ACCEPT(x);
    return 1;
}

static int ax_finish(ax_record *s) {
    int64_t result;
#ifdef AX_LENGTH
    int fits = axiom_sum(NULL, s->matches, &result);
#else
    int fits = !__builtin_mul_overflow(s->matches, ax_coeffs[1], &result);
#endif
    if (fits) {
        printf("%" PRId64 "\n", result);
        return 1;
    }
    // Each Horner step multiplies by a size_t and adds a signed i64.
    // Reserve one extra bit per step for the addition. Two alternating
    // buffers keep the accumulator disjoint from the value being doubled.
    enum { degree = sizeof(ax_coeffs) / sizeof(ax_coeffs[0]) - 1,
           limbs = (64 + degree * (sizeof(size_t)*CHAR_BIT + 1) + 28) / 29 };
    uint32_t digits[2][limbs];
    size_t active = 0;
    ax_wide total = ax_i64(ax_coeffs[degree], digits[active]);
    for (size_t i = degree; i; --i) {
        ax_wide term = total;
        active ^= 1;
        total = (ax_wide){digits[active], 0, 0};
        for (size_t k = s->matches; k; k >>= 1) {
            if (k & 1) ax_add(&total, term);
            if (k > 1) ax_mul(&term, 2);
        }
        ax_add(&total, ax_i64(ax_coeffs[i-1], (uint32_t[3]){0}));
    }
    ax_print(total);
    return 1;
}

static void ax_destroy(ax_record *s) { (void)s; }
#else
typedef struct {
    size_t seen, n, cap;
    int32_t *data;
    int64_t partial;
    ax_wide total;
} ax_record;

static int ax_flush(ax_record *s) {
    int64_t part, next;
    int fits = axiom_sum(s->data, s->n, &part);
    if (!s->total.d && fits && !__builtin_add_overflow(s->partial, part, &next)) {
        s->partial = next;
        s->n = 0;
        return 1;
    }
    // Two limbs per map, plus enough for the sum over the entire record.
    const size_t capacity = @ELEMENT_LIMBS@ULL + (sizeof(size_t)*CHAR_BIT + 28)/29;
    if (!s->total.d) {
        if (capacity > SIZE_MAX / (2 * sizeof(uint32_t))) return 0;
        uint32_t *digits = calloc(2 * capacity, sizeof(*digits));
        if (!digits) return 0;
        s->total = ax_i64(s->partial, digits);
    }
    uint32_t *work = s->total.d + capacity;
    if (fits) {
        ax_add(&s->total, ax_i64(part, work));
    } else {
        // Only this block needs replay. The earlier exact total stays intact.
        for (size_t i = 0; i < s->n; ++i) {
            ax_wide x = ax_small(s->data[i], work);
@STAGES@
            ax_add(&s->total, x);
        }
    }
    s->n = 0;
    return 1;
}

static int ax_push(ax_record *s, int32_t x) {
    if (s->seen == SIZE_MAX) return 0;
    ++s->seen;
#ifdef AX_BLOCK
    if (s->n == AX_BLOCK && !ax_flush(s)) return 0;
#endif
    if (s->n == s->cap) {
        if (s->cap > SIZE_MAX / sizeof(*s->data) / 2) return 0;
        size_t cap = s->cap ? s->cap * 2 : 256;
        int32_t *next = realloc(s->data, cap * sizeof(*s->data));
        if (!next) return 0;
        s->data = next;
        s->cap = cap;
    }
    s->data[s->n++] = x;
    return 1;
}

static int ax_finish(ax_record *s) {
    if (!ax_flush(s)) return 0;
    if (s->total.d) ax_print(s->total);
    else printf("%" PRId64 "\n", s->partial);
    return 1;
}

static void ax_destroy(ax_record *s) {
    free(s->total.d);
    free(s->data);
}
#endif
