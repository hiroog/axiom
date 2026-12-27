// Arm 0 = plain loop, 1 = SIMD, 2..4 = requested team size.
#define AXIOM_LEARN 1
#include <limits.h>

typedef struct {
    uint64_t calls;
    double cost[5];  // seconds per element
    uint64_t stable, slow;
    double baseline;
} AxiomHistory;

static _Thread_local AxiomHistory histories[sizeof(size_t) * CHAR_BIT][4];
static _Thread_local int axiom_last = -1;
static _Thread_local const char *axiom_phase = "direct";

static int best_arm(const AxiomHistory *h, int cap) {
    int best = 1;
    for (int i = 0; i <= cap; ++i)
        if (h->cost[i] < h->cost[best]) best = i;
    return best;
}

static int worth_probe(double best, double alternative) {
    // Heuristic: a 10% chance of a 20% improvement in the alternative,
    // amortized over 32 future calls. Include a 1% measurement margin.
    double gain = (best - 0.80 * alternative) * 0.10 * 32;
    double overhead = alternative - best + 0.01 * best;
    return gain > overhead;
}

static int choose_arm(const AxiomHistory *h, int cap) {
    const int order[] = {1, 0, 2, 3, 4};
    if (h->calls < 2u * (cap + 1)) {
        axiom_phase = "sample";
        return order[h->calls / 2];
    }
    int best = best_arm(h, cap);
    axiom_phase = h->stable >= 16 ? "hold" : "track";
    if (h->stable < 16 && h->calls % 8 == 7) {
        int probe = (int)((h->calls / 8) % cap);
        if (probe >= best) ++probe;
        if (worth_probe(h->cost[best], h->cost[probe])) {
            axiom_phase = "probe";
            return probe;
        }
    }
    return best;
}

static void observe(AxiomHistory *h, int cap, int arm, double sample) {
    double old = h->cost[arm];
    if (h->calls < 2u * (cap + 1)) {
        if (h->calls % 2 == 0 || sample < old) h->cost[arm] = sample;
    } else {
        int best = best_arm(h, cap);
        if (arm == best && h->baseline > 0 && sample > 1.5 * h->baseline) {
            // Keep the reference frozen during a possible regime change.
            if (++h->slow == 3) {
                *h = (AxiomHistory){0};
                axiom_phase = "restart";
            }
            return;
        }
        h->cost[arm] = old * 0.75 + sample * 0.25;
        if (best_arm(h, cap) != best) {
            h->stable = h->slow = 0;
            h->baseline = 0;
        } else if (arm == best) {
            h->slow = 0;
            if (h->stable < 16) {
                h->baseline = h->stable ? 0.875 * h->baseline + 0.125 * sample : sample;
                ++h->stable;
            }
        }
    }
    ++h->calls;
}
