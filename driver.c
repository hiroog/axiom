// Appended after axiom_sum by native.py. Read one JSON array of signed i32.
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

static int space(int c) {
    return c == ' ' || c == '\n' || c == '\r' || c == '\t';
}

static int skip(int c) {
    while (space(c)) c = getchar();
    return c;
}

static int digit(int c) {
    return c >= '0' && c <= '9';
}

static int integer(int *cursor, int32_t *out) {
    int c = *cursor;
    int negative = c == '-';
    if (negative) c = getchar();
    if (!digit(c)) return 0;
    int leading_zero = c == '0';
    int64_t value = 0;
    do {
        value = value * 10 + (c - '0');
        if (value > (negative ? 2147483648LL : 2147483647LL)) return 0;
        c = getchar();
        if (leading_zero && digit(c)) return 0;
    } while (digit(c));
    *out = (int32_t)(negative ? -value : value);
    *cursor = skip(c);
    return 1;
}

int main(void) {
    int32_t *data = NULL;
    size_t n = 0, cap = 0;
    int status = 1;
    int64_t result;
    if (skip(getchar()) != '[') goto invalid;
    int c = skip(getchar());
    if (c != ']') {
        for (;;) {
            int32_t x;
            if (!integer(&c, &x)) goto invalid;
            if (n == cap) {
                if (cap > SIZE_MAX / sizeof(*data) / 2) goto memory;
                cap = cap ? cap * 2 : 256;
                int32_t *next = realloc(data, cap * sizeof(*data));
                if (!next) goto memory;
                data = next;
            }
            data[n++] = x;
            if (c == ']') break;
            if (c != ',') goto invalid;
            c = skip(getchar());
        }
    }
    if (skip(getchar()) != EOF || ferror(stdin)) goto invalid;
    if (!axiom_sum(data, n, &result)) {
        fputs("i64 overflow: use the Python backend\n", stderr);
        goto done;
    }
    printf("%" PRId64 "\n", result);
    status = 0;
    goto done;
invalid:
    fputs("expected one JSON array of i32 integers\n", stderr);
    goto done;
memory:
    fputs("input too large or out of memory\n", stderr);
done:
    free(data);
    return status;
}
