"""Soft root quotas for competitive play. No child is removed from PUCT."""
from collections import deque
import math


class RootExploration:
    def __init__(self, children, simulations, board):
        self.children = sorted(children, key=lambda n: -n.prior)
        self.initial = {c.move: c.q_value for c in children if c.visit_count}
        self.tactical = set()
        self.pending = deque()
        self.phase = -1
        self.rounds = []
        self.board = board

        n = len(self.children)
        floor = min(20, max(1, simulations // (12 * n)))
        stages = [(n, 1), (n, floor)]
        # Scale the suggested 20/50/150/500 increments to the available
        # budget. Leave the majority of visits to unrestricted PUCT.
        if simulations >= 1024:
            for width, target in ((18, 70), (10, 220), (5, 720)):
                stages.append((min(n, width), max(floor, target * simulations // 12000)))
        self.stages = stages

    def _plan(self):
        n = len(self.children)
        while self.phase + 1 < len(self.stages):
            self.phase += 1
            width, target = self.stages[self.phase]
            if self.phase == 1:
                for c in self.children:
                    self.initial.setdefault(c.move, c.q_value)
                    if (c.move.promotion or self.board.is_capture(c.move)
                            or self.board.gives_check(c.move)):
                        self.tactical.add(c.move)
            pool = self.children
            if width < n:
                # Re-rank the entire root every time, including earlier outsiders.
                def merit(c):
                    return c.q_value + .35 * math.sqrt(c.prior)
                pool = sorted(self.children, key=merit, reverse=True)[:width]
                outsiders = [c for c in self.children if c not in pool]
                rising = max(outsiders, key=lambda c: c.q_value - self.initial[c.move])
                if rising.q_value - self.initial[rising.move] >= .08:
                    pool[-1] = rising
                forcing = [c for c in outsiders if c.move in self.tactical and c not in pool]
                if forcing:
                    pool[-2] = max(forcing, key=merit)
            self.pending.extend(c for c in pool if c.visit_count < target)
            if self.pending:
                self.rounds.append((width, target))
                self.target = target
                return

    def batch(self, batch_size):
        if not self.pending:
            self._plan()
        if not self.pending:
            return []
        # One outstanding evaluation per child. Flush before advancing stages.
        count = batch_size if self.phase == 0 else max(1, batch_size // (2 if self.phase == 1 else 3))
        forced = []
        for _ in range(len(self.pending)):
            c = self.pending.popleft()
            if c.visit_count >= self.target:
                continue
            forced.append(c)
            if c.visit_count + 1 < self.target:
                self.pending.append(c)
            if len(forced) >= count:
                break
        return forced

    def report(self):
        counts = [c.visit_count for c in self.children]
        return dict(legal=len(counts), visited=sum(v > 0 for v in counts),
                    minimum=min(counts), stages=self.rounds,
                    reached={target: sum(v >= target for v in counts) for _, target in self.rounds})
