"""Per-root alpha-beta. Evaluators return scores from the root player's perspective."""
import time
from collections import Counter
import chess
from fastgame.tactics import ordered


class Search:
    def __init__(self, board, candidates, evaluate, deadline=None, mate=10.0):
        self.board = board
        self.root = board.ply()
        self.candidates = candidates
        self.evaluate = evaluate
        self.deadline = deadline
        self.mate = mate
        self.table = {}
        self.killers = {}
        self.history = Counter()
        self.stats = Counter()

    def key(self, ply):
        b = self.board
        # The root is fixed. Keep the reversible path because scores include repetition.
        reversible = min(ply, b.halfmove_clock)
        path = tuple(b.move_stack[-reversible:]) if reversible else ()
        return b._transposition_key(), b.ep_square, b.halfmove_clock, path, ply

    def store(self, key, entry):
        if len(self.table) >= 32768:
            self.table.clear()
        self.table[key] = entry

    def run(self, depth, alpha=float('-inf'), beta=float('inf')):
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise TimeoutError
        self.stats['nodes'] += 1
        b = self.board
        ply = b.ply() - self.root
        maximizing = ply % 2 == 0
        if b.is_checkmate():
            return (self.mate + depth) * (-1 if maximizing else 1), None
        if b.is_insufficient_material() or b.is_fifty_moves() or b.is_repetition(3) or b.is_stalemate():
            return 0., None
        key = self.key(ply)
        original = alpha, beta
        entry = self.table.get(key)
        if entry and entry[0] == depth:
            _, score, bound, move = entry
            self.stats['hits'] += 1
            if bound == 'exact':
                return score, move
            if bound == 'lower':
                alpha = max(alpha, score)
            else:
                beta = min(beta, score)
            if alpha >= beta:
                return score, move
        if not depth:
            score = self.evaluate(b)
            self.store(key, (0, score, 'exact', None))
            return score, None

        moves = ordered(b, self.candidates(b, ply), self.deadline)
        preferred = entry[3] if entry else None
        killers = self.killers.get(ply, ())
        # Preserve SEE and neural order among equally ranked moves.
        def priority(m):
            if m == preferred:
                return 3, 0
            if m in killers:
                return 2, -killers.index(m)
            return 1, self.history[b.turn, m]
        if preferred or killers or self.history:
            moves.sort(key=priority, reverse=True)
        best = None
        value = float('-inf') if maximizing else float('inf')
        for move in moves:
            b.push(move)
            try:
                score, _ = self.run(depth-1, alpha, beta)
            finally:
                b.pop()
            if best is None or (score > value if maximizing else score < value):
                value, best = score, move
            if maximizing:
                alpha = max(alpha, value)
            else:
                beta = min(beta, value)
            if beta <= alpha:
                self.stats['cutoffs'] += 1
                if not move.promotion and not b.is_capture(move):
                    self.killers[ply] = (move, *(m for m in killers if m != move))[:2]
                    self.history[b.turn, move] += depth * depth
                break
        if best is None:
            return self.evaluate(b), None
        bound = 'upper' if value <= original[0] else 'lower' if value >= original[1] else 'exact'
        self.store(key, (depth, value, bound, best))
        return value, best

    def iteration(self, depth, previous):
        if previous is not None and depth >= 4 and abs(previous) <= 1:
            low, high = previous - .22, previous + .22
            score, move = self.run(depth, low, high)
            if low < score < high:
                return score, move
            self.stats['retries'] += 1
        return self.run(depth)
