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
    int stream = argc == 2 && !strcmp(argv[1], "--stream");
    if (argc != 1 && !stream) return 2;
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
        evaluate(input);
        if (fflush(stdout) || ferror(stdout)) { status = 1; break; }
    } while (stream);
    for (size_t i = 0; i < ARITY; i++) mpz_clear(input[i]);
    free(buf);
    return status;
}
