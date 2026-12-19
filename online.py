"""Online policy embedded verbatim in generated learn programs."""
from heapq import nsmallest
from time import perf_counter_ns


class Learner:
    """Two arms per size bucket and prefix shape. One observation per call."""

    def __init__(self, k, threshold, clock=perf_counter_ns):
        self.k = k
        self.threshold = threshold
        self.clock = clock
        self.history = {}
        self.last = None

    def __call__(self, data):
        n = len(data)
        if self.k == 0 or n <= self.k:
            self.last = 'direct'
            return sorted(data) if self.k else []

        prefix = data[:16]
        if prefix == sorted(prefix):
            shape = 'ascending'
        elif prefix == sorted(prefix, reverse=True):
            shape = 'descending'
        else:
            shape = 'mixed'

        key = (n.bit_length(), shape)
        count, estimates = self.history.get(key, (0, {}))
        if count == 0:
            heap = n >= self.threshold and n > 16 * self.k and shape == 'mixed'
            arm = 'heap' if heap else 'sort'
        else:
            arm = min(estimates, key=estimates.get)
            # Probe the alternative on call 2 and every 32nd call thereafter.
            if count == 1 or (count + 1) % 32 == 0:
                arm = 'heap' if arm == 'sort' else 'sort'

        start = self.clock()
        if arm == 'heap':
            result = nsmallest(self.k, data)
        else:
            result = sorted(data)[:self.k]
        elapsed = self.clock() - start
        estimates[arm] = 0.75 * estimates.get(arm, elapsed) + 0.25 * elapsed
        self.history[key] = (count + 1, estimates)
        self.last = arm
        return result
