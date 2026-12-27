// Private, local cache for one generated kernel. No input values are stored.
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#ifdef AX_SCALAR_PROFILE
static const char profile_id[] = "axiom-scalar-1:" AXIOM_KERNEL_ID;
typedef Policy Snapshot[2];
#define PROFILE_DATA policies
#else
static const char profile_id[] = "axiom-native-1:" AXIOM_KERNEL_ID;
typedef AxiomHistory Snapshot[sizeof(size_t) * CHAR_BIT][4];
#define PROFILE_DATA histories
#endif

static uint32_t checksum(const void *memory, size_t n) {
    const unsigned char *p = memory;
    uint32_t value = 2166136261u;
    while (n--) value = (value ^ *p++) * 16777619u;
    return value;
}

#ifndef AX_SCALAR_PROFILE
static int valid_history(const AxiomHistory *h) {
    if (h->calls > UINT64_MAX / 2 || h->stable > 16 || h->slow > 2 ||
        !isfinite(h->baseline) || h->baseline < 0 || h->baseline > 3600) return 0;
    for (int i = 0; i < 5; ++i)
        if (!isfinite(h->cost[i]) || h->cost[i] < 0 || h->cost[i] > 3600) return 0;
    return 1;
}

static int valid_snapshot(const Snapshot copy) {
    for (size_t i = 0; i < sizeof(Snapshot) / sizeof(copy[0]); ++i)
        for (int j = 0; j < 4; ++j)
            if (!valid_history(&copy[i][j])) return 0;
    return 1;
}
#endif

static int load_profile(const char *path) {
    struct stat info;
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return errno == ENOENT;
    if (fstat(fd, &info) || !S_ISREG(info.st_mode)) { close(fd); return 0; }
    FILE *f = fdopen(fd, "rb");
    if (!f) { close(fd); return 0; }
    char id[sizeof profile_id];
    Snapshot copy;
    uint32_t sum;
    int ok = fread(id, sizeof id, 1, f) == 1 && !memcmp(id, profile_id, sizeof id)
        && fread(copy, sizeof copy, 1, f) == 1 && fread(&sum, sizeof sum, 1, f) == 1
        && sum == checksum(copy, sizeof copy) && fgetc(f) == EOF && !ferror(f);
    fclose(f);
    if (!ok || !valid_snapshot(copy)) return 0;
    memcpy(PROFILE_DATA, copy, sizeof copy);
    return 1;
}

static int save_profile(const char *path) {
    char *tmp = malloc(strlen(path) + sizeof ".XXXXXX");
    if (!tmp) return 0;
    sprintf(tmp, "%s.XXXXXX", path);
    int fd = mkstemp(tmp);
    if (fd < 0) { free(tmp); return 0; }
    FILE *f = fdopen(fd, "wb");
    uint32_t sum = checksum(PROFILE_DATA, sizeof PROFILE_DATA);
    int ok = f && fwrite(profile_id, sizeof profile_id, 1, f) == 1
        && fwrite(PROFILE_DATA, sizeof PROFILE_DATA, 1, f) == 1
        && fwrite(&sum, sizeof sum, 1, f) == 1;
    if (f) {
        if (fclose(f)) ok = 0;
    } else close(fd);
    if (ok) ok = rename(tmp, path) == 0;
    if (!ok) unlink(tmp);
    free(tmp);
    return ok;
}
