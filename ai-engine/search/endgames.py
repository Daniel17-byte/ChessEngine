"""Local Syzygy root probing, with fallback on incomplete coverage."""
from config import paths as layout
from functools import lru_cache
import logging
import os
from pathlib import Path
import time
import chess.syzygy

LOG = logging.getLogger(__name__)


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
    # Always finish tiny local probes, even if inference already spent its budget.
    tiny = board.occupied.bit_count() <= 4
    work = board.copy()
    scores = []
    try:
        # Check root coverage before probing every successor.
        tb.probe_wdl(work)
        for move in work.legal_moves:
            if not tiny and deadline is not None and time.monotonic() >= deadline:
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
            # DTZ is distance to a pawn move/capture, not distance to mate.
            # Do not reward giving away a queen to reset the halfmove clock.
            exposed = False
            if outcome > 0 and board.queens & board.occupied_co[board.turn]:
                queens = work.queens & work.occupied_co[board.turn]
                exposed = any(work.generate_legal_captures(to_mask=queens))
            # Near the claim threshold always prioritise DTZ progress.
            keep = not exposed if board.halfmove_clock < 80 else True
            scores.append(((outcome, keep, -outcome * distance, not work.is_repetition(2)), move))
            work.pop()
    except (KeyError, OSError):
        return None
    if not scores:
        return None
    rank, move = max(scores, key=lambda pair: pair[0])
    LOG.info("Syzygy: %s outcome=%+d", move, rank[0])
    return move


def root_solution(board, depth, deadline=None, cancel=None):
    """Probe first, then improve a known win with a bounded shortest-mate proof."""
    from search.mate_search import forced_mate
    exact = table_move(board, deadline)
    if exact is None:
        return None, None
    stop = time.monotonic() + .04
    if deadline is not None:
        stop = min(deadline, stop)
    mate = forced_mate(board, min(depth or 1, 5), stop, cancel=cancel)
    return (mate[0], mate) if mate else (exact, None)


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
