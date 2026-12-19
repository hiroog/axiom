// Embedded in the learn backend. Arm 0 = plain loop, 1 = SIMD, 2..4 = team size.
#define AXIOM_LEARN 1
#include <limits.h>

typedef struct {
    uint64_t calls;
    double cost[5];
} AxiomHistory;

static _Thread_local AxiomHistory histories[sizeof(size_t) * CHAR_BIT][4];
static _Thread_local int axiom_last = -1;

static int choose_arm(const AxiomHistory *h, int cap) {
    // Sample each implementation twice. Start with one thread and SIMD.
    const int order[] = {1, 0, 2, 3, 4};
    if (h->calls < 2u * (cap + 1)) return order[h->calls / 2];
    int best = 1;
    for (int i = 0; i <= cap; ++i)
        if (h->cost[i] < h->cost[best]) best = i;
    if (h->calls % 64 == 63) {
        int probe = (int)((h->calls / 64) % cap);
        if (probe >= best) ++probe;
        // Revisit costly alternatives once every four rounds, not every round.
        uint64_t round = h->calls / 64 / cap;
        if (h->cost[probe] <= 2 * h->cost[best] || round % 4 == 3) return probe;
    }
    return best;
}

static void observe(AxiomHistory *h, int cap, int arm, double sample) {
    double old = h->cost[arm];
    if (h->calls < 2u * (cap + 1)) {
        // Avoid charging thread creation against every future call.
        if (h->calls % 2 == 0 || sample < old) h->cost[arm] = sample;
    } else {
        h->cost[arm] = old * 0.75 + sample * 0.25;
    }
    ++h->calls;
}
