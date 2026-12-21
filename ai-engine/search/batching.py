"""Per-search batch sizing. The caller retains the hard visit and clock limits."""


class BatchPlan:
    def __init__(self, cap):
        self.cap = min(cap, 128)
        self.width = 32
        self.filled = 0
        self.peak_cost = 0.
        self.sizes = {}

    def choose(self, visits, remaining, uncertain=False, seconds=None):
        # Small early batches give PUCT feedback before committing many leaves.
        if visits < 16:
            width = 8
        elif visits < 64:
            width = 16
        elif visits < 128 or remaining <= 64:
            width = 32
        else:
            width = min(self.width, 64 if uncertain or remaining <= 192 else 128)
        if seconds is not None and self.peak_cost:
            # Leave room for jitter. Never grow the batch near the deadline.
            if seconds < max(.012, self.peak_cost * 1.6):
                return 0
            if seconds < self.peak_cost * 3:
                width = min(width, 16)
        return min(self.cap, remaining, width)

    def observe(self, requested, actual, elapsed=None):
        self.sizes[actual] = self.sizes.get(actual, 0) + 1
        if elapsed is not None:
            self.peak_cost = max(.9 * self.peak_cost, elapsed)
        # Duplicate leaves flush a batch early. Avoid repeatedly asking for
        # more parallel work than the current tree can supply.
        if actual < requested * .75:
            self.width = max(16, requested // 2)
            self.filled = 0
        elif requested >= self.width and actual == requested:
            self.filled += 1
            if self.filled >= 2:
                self.width = min(128, self.width * 2)
                self.filled = 0


class InferenceTuner:
    """Compare measured host-to-host neural throughput, periodically retry larger batches."""
    def __init__(self):
        self.rates = {}
        self.samples = {}
        self.rounds = 0

    def observe(self, rows, elapsed):
        if rows < 24 or elapsed <= 0:
            return
        size = 128 if rows >= 96 else 64 if rows >= 48 else 32
        rate = rows / elapsed
        self.rates[size] = .8 * self.rates.get(size, rate) + .2 * rate
        self.samples[size] = self.samples.get(size, 0) + 1

    def limit(self, width):
        self.rounds += 1
        if width < 64 or self.rounds % 12 == 0:
            return width
        candidates = [s for s, n in self.samples.items() if s <= width and n >= 3]
        if width not in candidates:
            return width
        best = max(candidates, key=self.rates.get)
        return best if self.rates[best] > self.rates[width] * 1.10 else width
