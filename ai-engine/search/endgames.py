"""Local Syzygy root probing, with fallback on incomplete coverage."""
from config import paths as layout
from functools import lru_cache
import logging
import os
from pathlib import Path
import time
import chess.syzygy
from search.native_search import rust
from search.tactical_kernels import key, reversible_keys

LOG = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def tables():
    paths = os.environ.get("SYZYGY_PATH", "").split(os.pathsep)
    folders = [layout.RESOURCES / "syzygy", *(Path(p) for p in paths if p)]
    tb = chess.syzygy.Tablebase()
    count = 0
    folders = [str(p) for p in dict.fromkeys(folders) if p.is_dir()]
    for folder in folders:
        count += tb.add_directory(folder)
    if count and hasattr(rust, 'Syzygy') and os.getenv('CHESS_RUST_SYZYGY', '1') != '0':
        try:
            tb.native = rust.Syzygy(folders)
            LOG.info("Rust Syzygy indexed %d files", tb.native.files)
        except OSError as exc:
            LOG.warning("Rust Syzygy unavailable, using python-chess: %s", exc)
    return tb if count else None


def _native(tb):
    return getattr(tb, 'native', None) if type(tb) is chess.syzygy.Tablebase else None


def native_tables(probe):
    # Custom probes, including test doubles, must retain their own semantics.
    if probe is _default_probe and hasattr(rust, 'Syzygy'):
        return _native(tables())
    return None


def table_move(board, deadline=None):
    if board.castling_rights or board.occupied.bit_count() > 7 or board.is_game_over():
        return None
    tb = tables()
    if tb is None:
        return None
    # Always finish tiny local probes, even if inference already spent its budget.
    tiny = board.occupied.bit_count() <= 4
    native = _native(tb)
    if native is not None and type(board) is chess.Board and not board.chess960:
        keys = reversible_keys(board)
        seconds = None if deadline is None else deadline - time.monotonic()
        result = native.root(keys, board.halfmove_clock, seconds)
        if result is not None:
            move, outcome = result
            move = chess.Move(*move)
            LOG.info("Rust Syzygy: %s outcome=%+d", move, outcome)
            return move
        if not tiny and deadline is not None and time.monotonic() >= deadline:
            return None
    work = board.copy()
    scores = []
    incomplete = False
    try:
        tb.probe_wdl(work)
    except (KeyError, OSError):
        # A capture into a covered ending can still prove a win.
        incomplete = True
    moves = sorted(work.legal_moves, key=work.is_capture, reverse=True)
    for move in moves:
        if not tiny and deadline is not None and time.monotonic() >= deadline:
            incomplete = True
            break
        zeroing = work.is_zeroing(move)
        work.push(move)
        try:
            if work.is_checkmate():
                return move
            if work.is_game_over() or work.is_repetition(3) or work.is_fifty_moves():
                dtz = 0
            elif zeroing:
                # The clock was reset. WDL alone suffices, even without DTZ.
                wdl = -tb.probe_wdl(work)
                dtz = wdl // 2 if abs(wdl) == 2 else 0
            else:
                dtz = -tb.probe_dtz(work)
            outcome = 0
            if dtz and abs(dtz) + work.halfmove_clock <= 100:
                outcome = 1 if dtz > 0 else -1
            distance = 1 if zeroing else abs(dtz)
            exposed = False
            if outcome > 0 and board.queens & board.occupied_co[board.turn]:
                queens = work.queens & work.occupied_co[board.turn]
                exposed = any(work.generate_legal_captures(to_mask=queens))
            keep = not exposed if board.halfmove_clock < 80 else True
            scores.append(((outcome, keep, -outcome * distance, not work.is_repetition(2)), move))
        except (KeyError, OSError):
            incomplete = True
        finally:
            work.pop()
    if not scores:
        return None
    rank, move = max(scores, key=lambda pair: pair[0])
    if incomplete and rank[0] != 1:
        return None
    LOG.info("Syzygy: %s outcome=%+d", move, rank[0])
    return move


def root_solution(board, depth, deadline=None, cancel=None, *, stats=None):
    """Probe first, then improve a known win with a bounded shortest-mate proof."""
    from search.mate_search import forced_mate
    exact = table_move(board, deadline)
    if exact is None:
        return None, None
    now = time.monotonic()
    stop = now + .04
    target = min(depth or 1, 5)
    if deadline is not None:
        remaining = deadline - now
        if remaining >= .5 and depth and depth > 1 and table_value(board) == 1:
            from search.mate_search import mate_plan
            target, _ = mate_plan(board, depth, remaining)
            stop = now + min(.25, remaining * .10)
        stop = min(deadline, stop)
    if stats is not None:
        stats['target'] = target
    mate = forced_mate(board, target, stop, cancel=cancel, stats=stats)
    return (mate[0], mate) if mate else (exact, None)


def table_value(board):
    """Side-to-move outcome for a nonterminal leaf, respecting the 50-move clock."""
    if board.castling_rights or board.occupied.bit_count() > 7:
        return None
    tb = tables()
    if tb is None:
        return None
    native = _native(tb)
    if native is not None and type(board) is chess.Board and not board.chess960:
        value = native.value(key(board), board.halfmove_clock)
        if value is not None:
            return value
    try:
        wdl = tb.probe_wdl(board)
        if abs(wdl) < 2:
            return 0
        if board.halfmove_clock and abs(tb.probe_dtz(board)) + board.halfmove_clock > 100:
            return 0
        return wdl // 2
    except (KeyError, OSError):
        return None


_default_probe = table_value
