// Appended after axiom_sum by native.py. Read one array, or one per line in stream mode.
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int stream;

static int space(int c) {
    return c == ' ' || (!stream && c == '\n') || c == '\r' || c == '\t';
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

static int record(int first, int stats) {
    int32_t *data = NULL;
    size_t n = 0, cap = 0;
    int status = 1;
    int64_t result;
    if (skip(first) != '[') goto invalid;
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
    c = skip(getchar());
    if ((c != EOF && !(stream && c == '\n')) || ferror(stdin)) goto invalid;
    if (!axiom_sum(data, n, &result)) {
        fputs("i64 overflow: use the Python backend\n", stderr);
        goto done;
    }
    printf("%" PRId64 "\n", result);
    if (stream) fflush(stdout);
#ifdef AXIOM_LEARN
    if (stats) {
        const char *name = axiom_last < 0 ? "checked" : axiom_last == 0 ? "plain" :
                           axiom_last == 1 ? "simd" : "parallel";
        fprintf(stderr, "n=%zu mode=%s requested_threads=%d phase=%s\n", n, name,
                axiom_last > 1 ? axiom_last : 1, axiom_phase);
    }
#else
    (void)stats;
#endif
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

int main(int argc, char **argv) {
    int stats = 0;
#ifdef AXIOM_LEARN
    const char *profile = NULL;
#endif
    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--stream")) stream = 1;
#ifdef AXIOM_LEARN
        else if (!strcmp(argv[i], "--stats")) stats = 1;
        else if (!strcmp(argv[i], "--profile") && !profile && i + 1 < argc &&
                 argv[i+1][0] && strncmp(argv[i+1], "--", 2)) profile = argv[++i];
#endif
        else {
            fprintf(stderr, "unsupported option: %s\n", argv[i]);
            return 2;
        }
    }
#ifdef AXIOM_LEARN
    if (profile && !load_profile(profile)) {
        fprintf(stderr, "invalid or incompatible native profile: %s\n", profile);
        return 2;
    }
#endif
    if (!stream) {
        if (record(getchar(), stats)) return 1;
    } else {
        int first;
        while ((first = getchar()) != EOF)
            if (record(first, stats)) return 1;
    }
    if (ferror(stdin) || fflush(stdout) || ferror(stdout)) return 1;
#ifdef AXIOM_LEARN
    if (profile && !save_profile(profile)) {
        fprintf(stderr, "cannot save native profile: %s\n", profile);
        return 2;
    }
#endif
    return 0;
}
