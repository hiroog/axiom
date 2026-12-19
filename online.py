"""Online policy embedded verbatim in generated learn programs."""
import json
import math
import os
from pathlib import Path
import tempfile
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

    @staticmethod
    def probe_due(count, estimates):
        # Approximate a 5% exploration budget. A forced refresh bounds staleness.
        request = count + 1
        if request == 2 or request % 256 == 0:
            return True
        if request % 32:
            return False
        fast, slow = sorted(estimates.values())
        interval = request & -request  # largest power of two dividing request
        return slow - fast <= 0.05 * interval * fast

    def load(self, path):
        path = Path(path)
        if not path.exists():
            return
        try:
            obj = json.loads(path.read_text(encoding='utf-8'))
            if (type(obj['take']) is not int or type(obj['threshold']) is not int
                    or obj['format'] != 'axiom-learn-1' or obj['take'] != self.k
                    or obj['threshold'] != self.threshold or type(obj['rows']) is not list):
                raise ValueError
            history = {}
            for row in obj['rows']:
                bits, shape, count, estimates = row
                key = (bits, shape)
                if (type(bits) is not int or not 1 <= bits <= 63
                        or shape not in ('ascending', 'descending', 'mixed')
                        or key in history or type(count) is not int or count < 1
                        or type(estimates) is not dict
                        or not estimates.keys() <= {'sort', 'heap'}
                        or len(estimates) != min(count, 2)
                        or any(type(x) not in (float, int) or not math.isfinite(x)
                               or x < 0 for x in estimates.values())):
                    raise ValueError
                history[key] = (count, estimates)
        except (TypeError, KeyError, ValueError, OverflowError, RecursionError) as error:
            raise ValueError(f'invalid or incompatible profile: {path}') from error
        self.history = history

    def save(self, path):
        path = Path(path)
        obj = {'format': 'axiom-learn-1', 'take': self.k, 'threshold': self.threshold,
               'rows': [[*key, count, times] for key, (count, times) in self.history.items()]}
        tmp = tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False,
                                          encoding='utf-8')
        try:
            with tmp:
                json.dump(obj, tmp, allow_nan=False)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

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
            if self.probe_due(count, estimates):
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
