"""Opponent coverage within the existing competitive simulation budget."""
from collections import deque
from search import clock as timing


class ReplyCoverage:
    def __init__(self, budget, board=None):
        self.board = board
        self.target = min(3, max(1, budget // 4000))
        self.remaining = budget // 20
        self.limit = self.remaining
        self.allowance = self.limit
        self.focus_order = []
        self.queues = {}
        self.focus = set()
        self.refresh = 0

    def update(self, children, completed):
        if self.remaining and completed >= self.refresh:
            self.focus_order = sorted(children, key=lambda c: (c.visit_count, c.prior), reverse=True)[:5]
            self.focus = set(self.focus_order)
            self.refresh = completed + 64
            if self.board is not None:
                # The requested cap may be much larger than the timed search.
                # Reserve most visits for PUCT even on an interrupted round.
                self.allowance = min(self.limit, 32 + completed // 3) - (self.limit - self.remaining)

    def supplement(self, forced, batch_size):
        """Reserve up to one eighth of a batch for underexplored contenders."""
        slots = min(batch_size // 8, batch_size - len(forced), self.allowance)
        if slots <= 0:
            return
        for parent in self.focus_order:
            if parent in forced or not parent.children:
                continue
            if parent.visit_count < len(parent.children) + 1:
                forced.append(parent)
                slots -= 1
                if not slots:
                    break

    def select(self, parent):
        if not self.remaining or self.allowance <= 0 or parent not in self.focus or not parent.children:
            return None
        if parent not in self.queues:
            if self.board is not None:
                work = self.board.copy(stack=False)
                work.push(parent.move)
                def priority(child):
                    move = child.move
                    forcing = move.promotion or work.is_capture(move) or work.gives_check(move)
                    return (child.visit_count, -child.prior - (.08 if forcing else 0))
            else:
                def priority(child):
                    return -child.prior
            self.queues[parent] = deque(sorted(parent.children, key=priority))
        queue = self.queues[parent]
        for _ in range(len(queue)):
            reply = queue.popleft()
            if reply.visit_count >= self.target:
                continue
            queue.append(reply)
            if reply.virtual_loss:
                continue
            self.remaining -= 1
            self.allowance -= 1
            return reply
        return None

    def report(self, children):
        result = {}
        for node in sorted(children, key=lambda c: (c.visit_count, c.prior), reverse=True)[:5]:
            if node.children:
                counts = [c.visit_count for c in node.children]
                result[node.move.uci()] = dict(legal=len(counts), visited=sum(v > 0 for v in counts),
                                               minimum=min(counts))
        return result


def worst_replies(children, candidates):
    """Reply Q is from the opponent's perspective. Ignore isolated high values."""
    threats = {}
    for child in children:
        if child.move not in candidates:
            continue
        reply = max((r for r in child.children if r.visit_count >= 3),
                    key=lambda r: r.q_value, default=None)
        if reply is not None and reply.q_value + child.q_value >= .10:
            threats[child.move.uci()] = (reply.move.uci(), round(-reply.q_value, 4))
    return threats


def reply_width(profile, danger, tactical, seconds, clock_ms=None):
    """First-reply policy width. Mandatory tactical moves are added separately."""
    if timing.backend is not None:
        return timing.backend.reply_width(profile.get('rating', 0) >= 2500, profile.get('style') or '',
                                          danger >= 3, bool(tactical), seconds, clock_ms)
    if seconds < .08 or (clock_ms is not None and clock_ms < 5000):
        return 3
    if seconds < .18 or (clock_ms is not None and clock_ms < 15000):
        return 5
    width = 8 if danger >= 3 or tactical else 5
    if profile.get('rating', 0) >= 2500:
        width += 1
    if profile.get('style') == 'unpredictable':
        width += 3
    elif profile.get('style') == 'tactical':
        width += 2
    return min(width, 12 if seconds >= .45 else 8)
