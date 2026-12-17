"""Local Syzygy root probing, with fallback on incomplete coverage."""
from config import paths as layout
from functools import lru_cache
import os
from pathlib import Path
import time
import chess.syzygy


@lru_cache(maxsize=1)
def tables():
    path = Path(os.getenv("SYZYGY_PATH", layout.RESOURCES / "syzygy"))
    return chess.syzygy.open_tablebase(str(path)) if path.is_dir() else None


def table_move(board, deadline=None):
    if board.castling_rights or board.occupied.bit_count() > 7 or board.is_game_over():
        return None
    tb = tables()
    if tb is None:
        return None
    work = board.copy()
    scores = []
    try:
        # Check root coverage before probing every successor.
        tb.probe_wdl(work)
        for move in work.legal_moves:
            if deadline is not None and time.monotonic() >= deadline:
                return None
            zeroing = work.is_zeroing(move)
            work.push(move)
            if work.is_checkmate():
                return move
            if work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves():
                dtz = 0
            else:
                dtz = -tb.probe_dtz(work)
            outcome = 0
            if dtz and abs(dtz) + work.halfmove_clock <= 100:
                outcome = 1 if dtz > 0 else -1
            distance = (1 if zeroing else abs(dtz))
            scores.append(((outcome, -outcome * distance, not work.is_repetition(2)), move))
            work.pop()
    except (KeyError, OSError):
        return None
    return max(scores, key=lambda pair: pair[0])[1] if scores else None


def table_value(board):
    """Side-to-move outcome for a nonterminal leaf, respecting the 50-move clock."""
    if board.castling_rights or board.occupied.bit_count() > 7:
        return None
    tb = tables()
    if tb is None:
        return None
    try:
        wdl = tb.probe_wdl(board)
        if abs(wdl) < 2:
            return 0
        if board.halfmove_clock and abs(tb.probe_dtz(board)) + board.halfmove_clock > 100:
            return 0
        return wdl // 2
    except (KeyError, OSError):
        return None
