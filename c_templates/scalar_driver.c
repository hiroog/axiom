#define _POSIX_C_SOURCE 200809L
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <gmp.h>

_Static_assert(LONG_MAX == INT64_MAX && LONG_MIN == INT64_MIN, "requires 64-bit long");

static void evaluate(mpz_t *input) {
    mpz_t left, right;
    mpz_inits(left, right, NULL);
/* BODY */
    mpz_clears(left, right, NULL);
}

#if TRY_I64
// No output or GMP mutation before success. Replay always sees original inputs.
static int try_i64(mpz_t *input, int64_t *answer) {
/* FAST */
}
#endif

static unsigned long long hits, wide, overflow, skipped;

#if TRY_I64 && ADAPTIVE
#include <time.h>

enum { SAMPLES = 9, REST = 238 };
typedef struct {
    uint64_t ns[2][SAMPLES], median[2];
    unsigned count, rest, exact;
    unsigned long long rounds;
} Policy;
static Policy policies[2];

static unsigned sample_path(const Policy *p, unsigned j) {
    return (j ^ (j >> 1) ^ p->rounds) & 1;
}

static int valid_snapshot(const Policy copy[2]) {
    for (unsigned i = 0; i < 2; i++) {
        const Policy *p = &copy[i];
        if (p->count >= 2 * SAMPLES || p->rest > REST || p->exact > 1 ||
            (p->count && p->rest) || p->rounds > UINT64_MAX / 2) return 0;
        if (p->rounds && (!p->median[0] || !p->median[1])) return 0;
        if (!p->rounds && (p->exact || p->median[0] || p->median[1])) return 0;
        for (unsigned j = 0; j < p->count; j++) {
            unsigned path = sample_path(p, j);
            if (!p->ns[path][j / 2]) return 0;
        }
    }
    return 1;
}

#define AX_SCALAR_PROFILE 1
/* PROFILE */

static uint64_t now_ns(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return 0;
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static uint64_t median(uint64_t *a) {
    for (unsigned i = 1; i < SAMPLES; i++) {
        uint64_t value = a[i];
        unsigned j = i;
        while (j && a[j-1] > value) {
            a[j] = a[j-1];
            j--;
        }
        a[j] = value;
    }
    return a[SAMPLES/2];
}

static void observe(Policy *p, unsigned exact, uint64_t start, uint64_t end) {
    if (!start || end <= start) {
        // Never mix partial windows after an invalid clock reading.
        p->count = 0;
        p->rest = REST;
        return;
    }
    p->ns[exact][p->count / 2] = end - start;
    if (++p->count != 2 * SAMPLES) return;
    for (unsigned i = 0; i < 2; i++) p->median[i] = median(p->ns[i]);
    unsigned current = p->exact;
    uint64_t old = p->median[current], other = p->median[!current];
    if (other < old - old / 20) p->exact = !current;
    p->rounds++;
    p->count = 0;
    p->rest = REST;
}

static void report(void) {
    for (unsigned i = 0; i < 2; i++) {
        Policy *p = &policies[i];
        if (p->rounds)
            fprintf(stderr, "bucket=%s rounds=%llu try_ns=%llu exact_ns=%llu choice=%s\n",
                    i ? "large" : "small", p->rounds,
                    (unsigned long long)p->median[0], (unsigned long long)p->median[1],
                    p->exact ? "exact" : "try");
    }
}
#endif

static void run_path(mpz_t *input, unsigned exact) {
#if TRY_I64
    if (exact) {
        skipped++;
    } else {
        int64_t answer;
        int status = try_i64(input, &answer);
        if (status == 1) {
            hits++;
            printf("%ld\n", (long)answer);
            return;
        }
        if (status < 0) wide++;
        else overflow++;
    }
#endif
    evaluate(input);
}

static void dispatch(mpz_t *input) {
#if TRY_I64 && ADAPTIVE
    unsigned large = 0;
    for (unsigned i = 0; i < ARITY; i++) {
        if (!mpz_fits_slong_p(input[i])) {
            wide++;
            evaluate(input);
            return;
        }
        large |= !mpz_fits_sint_p(input[i]);
    }
    Policy *p = &policies[large];
    if (p->rest) {
        p->rest--;
        run_path(input, p->exact);
        return;
    }
    // Reverse each successive pair to avoid locking onto alternating inputs.
    unsigned exact = sample_path(p, p->count);
    uint64_t start = now_ns();
    run_path(input, exact);
    observe(p, exact, start, now_ns());
#else
    /* DEFAULT_DISPATCH */
#endif
}

static char *skip(char *s) {
    return s + strspn(s, " \t\r\n");
}

static int record(char *s, mpz_t *input) {
    s = skip(s);
    if (ARITY > 1 && *s++ != '[') return 0;
    for (size_t i = 0; i < ARITY; i++) {
        if (i && *s++ != ',') return 0;
        char *start = s = skip(s);
        if (*s == '-') s++;
        if (*s < '0' || *s > '9') return 0;
        if (*s == '0') s++;
        else s += strspn(s, "0123456789");
        char end = *s;
        *s = 0;
        int bad = mpz_set_str(input[i], start, 10);
        *s = end;
        if (bad || (INPUT_I32 && (mpz_cmp_si(input[i], INT32_MIN) < 0 ||
                                  mpz_cmp_si(input[i], INT32_MAX) > 0))) return 0;
        s = skip(s);
    }
    if (ARITY > 1 && *s++ != ']') return 0;
    return !*skip(s);
}

int main(int argc, char **argv) {
    int stream = 0, stats = 0;
#if TRY_I64 && ADAPTIVE
    const char *profile = NULL;
#endif
    for (int i = 1; i < argc; i++) {
        if (!stream && !strcmp(argv[i], "--stream")) stream = 1;
        else if (!stats && !strcmp(argv[i], "--stats")) stats = 1;
#if TRY_I64 && ADAPTIVE
        else if (!profile && !strcmp(argv[i], "--profile") && i+1 < argc && argv[i+1][0]
                 && strncmp(argv[i+1], "--", 2))
            profile = argv[++i];
#endif
        else {
            fputs("invalid options (profiles require learn with dynamic arithmetic)\n", stderr);
            return 2;
        }
    }
#if TRY_I64 && ADAPTIVE
    if (profile && !load_profile(profile)) {
        fputs("invalid or incompatible scalar profile\n", stderr);
        return 2;
    }
#endif
    mpz_t input[ARITY];
    for (size_t i = 0; i < ARITY; i++) mpz_init(input[i]);
    char *buf = NULL;
    size_t cap = 0;
    int status = 0;
    do {
        ssize_t n = getdelim(&buf, &cap, stream ? '\n' : 0, stdin);
        if (n < 0 && stream && feof(stdin)) break;
        if (n <= 0 || ferror(stdin) || memchr(buf, 0, n) || !record(buf, input)) {
            fputs("invalid integer input\n", stderr);
            status = 2;
            break;
        }
        dispatch(input);
        if (fflush(stdout) || ferror(stdout)) { status = 1; break; }
    } while (stream);
    for (size_t i = 0; i < ARITY; i++) mpz_clear(input[i]);
    if (stats) fprintf(stderr, "i64=%llu wide=%llu overflow=%llu skipped=%llu\n",
                       hits, wide, overflow, skipped);
#if TRY_I64 && ADAPTIVE
    if (stats) report();
    if (profile && !status && !save_profile(profile)) {
        fputs("cannot save scalar profile\n", stderr);
        status = 2;
    }
    if (profile && !status && stats)
        fprintf(stderr, "saved small=%u/%u large=%u/%u\n",
                policies[0].count, policies[0].rest, policies[1].count, policies[1].rest);
#endif
    free(buf);
    return status;
}
