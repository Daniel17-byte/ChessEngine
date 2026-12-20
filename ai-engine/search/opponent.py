"""Opponent coverage within the existing competitive simulation budget."""
from collections import deque


class ReplyCoverage:
    def __init__(self, budget):
        self.target = min(3, max(1, budget // 4000))
        self.remaining = budget // 20
        self.queues = {}
        self.focus = set()
        self.refresh = 0

    def update(self, children, completed):
        if self.remaining and completed >= self.refresh:
            self.focus = set(sorted(children, key=lambda c: (c.visit_count, c.prior),
                                    reverse=True)[:5])
            self.refresh = completed + 128

    def select(self, parent):
        # Only redirect a simulation already allocated to this root move.
        # This leaves the visit vote between our moves intact.
        if not self.remaining or parent not in self.focus or not parent.children:
            return None
        if parent not in self.queues:
            self.queues[parent] = deque(sorted(parent.children, key=lambda c: -c.prior))
        queue = self.queues[parent]
        for _ in range(len(queue)):
            reply = queue.popleft()
            if reply.visit_count >= self.target:
                continue
            queue.append(reply)
            if reply.virtual_loss:
                continue
            self.remaining -= 1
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
