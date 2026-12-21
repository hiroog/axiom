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

static void dispatch(mpz_t *input) {
#if TRY_I64
    static unsigned attempts, misses, cooldown;
    if (cooldown) {
        cooldown--;
        skipped++;
    } else {
        int64_t answer;
        int status = try_i64(input, &answer);
        if (ADAPTIVE) {
            misses += status != 1;
            if (++attempts == 16) {
                if (misses >= 12) cooldown = 32;
                attempts = misses = 0;
            }
        }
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
    for (int i = 1; i < argc; i++) {
        if (!stream && !strcmp(argv[i], "--stream")) stream = 1;
        else if (!stats && !strcmp(argv[i], "--stats")) stats = 1;
        else return 2;
    }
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
    free(buf);
    return status;
}
