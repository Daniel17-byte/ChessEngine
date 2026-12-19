"""Bounded defensive second opinion for competitive MCTS."""
import time

import chess

from fastgame.tactics import balance, quiet, see
from search.alpha_beta import Search
from search.endgames import table_value


def pressure(board, color):
    """Count attacked king-ring squares and distinct non-pawn attackers."""
    king = board.king(color)
    if king is None:
        return 0
    ring = chess.BB_KING_ATTACKS[king] | chess.BB_SQUARES[king]
    attackers = hits = 0
    for square in chess.scan_forward(ring):
        mask = board.attackers_mask(not color, square)
        hits += bool(mask)
        attackers |= mask
    return hits + (attackers & ~(board.pawns | board.kings)).bit_count()


def review(engine, board, moves, deadline, stats):
    """Compare full windows at equal depth. Never commit a partial iteration."""
    side = board.turn
    work = board.copy()
    cancel = getattr(engine, 'cancel_event', None)
    danger = pressure(board, side)
    stats.update(pressure=danger, depth=0, initial=moves[0].uci(), top_n=len(moves))
    choice = moves[0]

    def prediction(b):
        key = engine._position_key(b)
        if key not in engine._cache:
            if time.monotonic() >= deadline:
                raise TimeoutError
            engine._evaluate_batch([(b, key)])
        return engine._cache[key]

    def candidates(b, ply):
        if b.is_check():
            return list(b.legal_moves)
        policy, _ = prediction(b)
        ranked = sorted(policy, key=policy.get, reverse=True)
        width = 5 if ply == 1 else 3
        ring = chess.BB_KING_ATTACKS[b.king(side)]
        result = ranked[:width]
        for move in ranked[width:]:
            if (move.promotion or b.gives_check(move)
                    or (b.is_capture(move) and see(b, move, deadline) >= 100)):
                result.append(move)
            elif ply == 1 and danger >= 3:
                b.push(move)
                try:
                    if b.attacks_mask(move.to_square) & ring and pressure(b, side) > danger:
                        result.append(move)
                finally:
                    b.pop()
        return result

    def evaluate(b):
        sign = 1 if b.turn == side else -1
        _, value = prediction(b)
        tactical = quiet(b, depth=3, deadline=deadline)
        if abs(tactical) >= 29000:
            return sign * (9 if tactical > 0 else -9)
        swing = max(-.35, min(.35, (tactical - balance(b)) * .00065))
        risk = min(.09, .015 * max(0, pressure(b, side) - 2))
        return sign * (value + swing) - risk

    search = Search(work, candidates, evaluate, deadline)
    search.table_probe = table_value
    search.cancel_event = cancel
    for depth in range(2, 6 if len(moves) > 3 else 5):
        scores = {}
        try:
            for move in moves:
                work.push(move)
                try:
                    scores[move] = search.run(depth - 1)[0]
                finally:
                    work.pop()
        except TimeoutError:
            if cancel is not None and cancel.is_set():
                raise
            break
        if time.monotonic() >= deadline:
            break
        best = max(scores, key=scores.get)
        gap = scores[best] - scores[moves[0]]
        # Only a decisive refutation may overturn the vote after a single reply.
        margin = .40 if depth == 2 else (.16 if danger >= 3 else .22)
        choice = best if gap >= margin else moves[0]
        stats.update(depth=depth, gap=round(gap, 3), choice=choice.uci())
        if depth == 3 and len(moves) > 3:
            # Keep the original vote and the two strongest verified alternatives.
            moves = [moves[0], *sorted(moves[1:], key=scores.get, reverse=True)[:2]]
    return choice
