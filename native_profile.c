// Private, local cache for one generated kernel. No input values are stored.
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static const char profile_id[] = "axiom-native-1:" AXIOM_KERNEL_ID;

static uint32_t checksum(const void *memory, size_t n) {
    const unsigned char *p = memory;
    uint32_t value = 2166136261u;
    while (n--) value = (value ^ *p++) * 16777619u;
    return value;
}

static int valid_history(const AxiomHistory *h) {
    if (h->calls > UINT64_MAX / 2 || h->stable > 16 || h->slow > 2 ||
        !isfinite(h->baseline) || h->baseline < 0 || h->baseline > 3600) return 0;
    for (int i = 0; i < 5; ++i)
        if (!isfinite(h->cost[i]) || h->cost[i] < 0 || h->cost[i] > 3600) return 0;
    return 1;
}

static int load_profile(const char *path) {
    struct stat info;
    if (lstat(path, &info)) return errno == ENOENT;
    if (!S_ISREG(info.st_mode)) return 0;
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    char id[sizeof profile_id];
    AxiomHistory copy[sizeof(size_t) * CHAR_BIT][4];
    uint32_t sum;
    int ok = fread(id, sizeof id, 1, f) == 1 && !memcmp(id, profile_id, sizeof id)
        && fread(copy, sizeof copy, 1, f) == 1 && fread(&sum, sizeof sum, 1, f) == 1
        && sum == checksum(copy, sizeof copy) && fgetc(f) == EOF && !ferror(f);
    fclose(f);
    if (!ok) return 0;
    for (size_t i = 0; i < sizeof copy / sizeof copy[0]; ++i)
        for (int j = 0; j < 4; ++j)
            if (!valid_history(&copy[i][j])) return 0;
    memcpy(histories, copy, sizeof copy);
    return 1;
}

static int save_profile(const char *path) {
    char *tmp = malloc(strlen(path) + sizeof ".XXXXXX");
    if (!tmp) return 0;
    sprintf(tmp, "%s.XXXXXX", path);
    int fd = mkstemp(tmp);
    if (fd < 0) { free(tmp); return 0; }
    FILE *f = fdopen(fd, "wb");
    uint32_t sum = checksum(histories, sizeof histories);
    int ok = f && fwrite(profile_id, sizeof profile_id, 1, f) == 1
        && fwrite(histories, sizeof histories, 1, f) == 1
        && fwrite(&sum, sizeof sum, 1, f) == 1;
    if (f) {
        if (fclose(f)) ok = 0;
    } else close(fd);
    if (ok) ok = rename(tmp, path) == 0;
    if (!ok) unlink(tmp);
    free(tmp);
    return ok;
}
