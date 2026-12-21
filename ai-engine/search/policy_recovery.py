"""Inference-only policy extension. Never resize or reorder trained heads."""
import logging
import math
import time

import chess
import torch

from search.tactical_kernels import gain, quiet, see
from search.mate_search import forced_mate

LOG = logging.getLogger(__name__)


def standard_moves():
    for src in chess.SQUARES:
        mask = (chess.BB_KNIGHT_ATTACKS[src] | chess.BB_RANK_ATTACKS[src][0]
                | chess.BB_FILE_ATTACKS[src][0] | chess.BB_DIAG_ATTACKS[src][0])
        for dst in chess.scan_forward(mask):
            yield chess.Move(src, dst)
            if (src // 8, dst // 8) in ((1, 0), (6, 7)) and abs(src % 8 - dst % 8) <= 1:
                for piece in (chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT):
                    yield chess.Move(src, dst, piece)


class PolicyExtension:
    def __init__(self, names):
        self.size = len(names)
        self.mapping = {name: i for i, name in enumerate(names)}
        if len(self.mapping) != self.size:
            raise ValueError("Duplicate policy indices in move mapping")
        self.extra = [m for m in standard_moves() if m.uci() not in self.mapping]
        self.origins = 0
        self.promotions_only = all(m.promotion for m in self.extra)
        for move in self.extra:
            self.origins |= chess.BB_SQUARES[move.from_square]
            self.mapping[move.uci()] = len(self.mapping)

    def extend(self, board, row):
        if len(row) != self.size or not (board.occupied_co[board.turn] & self.origins):
            return row
        if self.promotions_only and not board.pawns & self.origins:
            return row
        missing = [m for m in self.extra if board.is_legal(m)]
        if not missing:
            return row
        # Compare against legal logits only. Estimate missing moves using
        # exchange value, with explicit handling of mate and stalemate.
        legal = list(board.legal_moves)
        scores = row.detach().float().cpu().tolist() if torch.is_tensor(row) else row.tolist()
        base = max((scores[i] for m in legal if (i := self.mapping.get(m.uci(), -1)) >= 0
                    and i < self.size and math.isfinite(scores[i])), default=0.)
        extra = [-math.inf] * len(self.extra)
        for move in missing:
            value = max(-4., min(3., see(board, move) / 400.))
            board.push(move)
            try:
                if board.is_checkmate():
                    value = 12.
                elif board.is_stalemate():
                    value = -8.
            finally:
                board.pop()
            extra[self.mapping[move.uci()] - self.size] = base + value
        if torch.is_tensor(row):
            return torch.cat((row, row.new_tensor(extra)))
        import numpy as np
        return np.concatenate((row, np.asarray(extra, dtype=row.dtype)))


def emergency_move(board, reason, deadline=None, *, children=(), policy=None):
    """Bounded, deterministic last resort for competitive play."""
    legal = list(board.legal_moves)
    if not legal:
        return None
    stop = time.monotonic() + .015
    if deadline is not None:
        stop = min(stop, deadline)

    def finish(move, source):
        LOG.warning("EMERGENCY_FALLBACK reason=%s source=%s move=%s fen=%s",
                    reason, source, move.uci(), board.fen())
        return move

    if time.monotonic() < stop:
        mate = forced_mate(board, 1, stop)
        if mate:
            return finish(mate[0], "mate")
    visited = [c for c in children if c.visit_count and c.move in legal]
    if visited:
        return finish(max(visited, key=lambda c: (c.visit_count, c.prior)).move, "visits")
    known = [(score, m.uci(), m) for m, score in (policy or {}).items()
             if m in legal and math.isfinite(score) and score > 0]
    if known:
        return finish(max(known)[2], "policy")
    legal.sort(key=lambda m: (-gain(board, m), m.uci()))
    best, high = legal[0], -math.inf
    work = board.copy()
    for move in legal:
        if time.monotonic() >= stop:
            break
        work.push(move)
        try:
            if work.is_game_over():
                score = 30000 if work.is_checkmate() else 0
            elif forced_mate(work, 1, stop):
                score = -30000
            else:
                score = -quiet(work, depth=3, deadline=stop)
                ring = chess.BB_KING_ATTACKS[work.king(not work.turn)]
                pressure = sum(work.is_attacked_by(work.turn, sq) for sq in chess.scan_forward(ring))
                score -= work.legal_moves.count() + 4 * pressure
        except TimeoutError:
            break
        finally:
            work.pop()
        if score > high:
            best, high = move, score
    return finish(best, "static" if high > -math.inf else "deadline")
