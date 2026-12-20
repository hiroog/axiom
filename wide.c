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

static int ax_print_exact(const int32_t *data, size_t n) {
    // Each map adds at most two limbs. The sum needs at most ceil(bits/29)
    // more since n fits in size_t and 10^9 > 2^29.
    const size_t capacity = @ELEMENT_LIMBS@ULL + (sizeof(size_t)*CHAR_BIT + 28)/29;
    if (capacity > SIZE_MAX / (2 * sizeof(uint32_t))) return 0;
    uint32_t *storage = calloc(2 * capacity, sizeof(*storage));
    if (!storage) return 0;
    ax_wide total = {storage, 0, 0};
    for (size_t i = 0; i < n; ++i) {
        ax_wide x = ax_small(data[i], storage + capacity);
@STAGES@
        ax_add(&total, x);
    }
    if (total.sign < 0) putchar('-');
    if (total.len == 0) putchar('0');
    else {
        printf("%" PRIu32, total.d[total.len - 1]);
        for (size_t i = total.len - 1; i-- > 0;)
            printf("%09" PRIu32, total.d[i]);
    }
    putchar('\n');
    free(storage);
    return 1;
}
