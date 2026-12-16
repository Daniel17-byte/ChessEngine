"""Bounded Stockfish review; labels are local heuristics, not Chess.com grades."""
import atexit
from functools import lru_cache
import threading
import chess
import chess.engine
from integrations.stockfish.stockfish_path import stockfish_path

LOCK = threading.Lock()
ENGINE = None
VALUES = {chess.PAWN: 100, chess.KNIGHT: 300, chess.BISHOP: 300, chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0}
BOOK = set()
# Small explicit repertoire; being in the opening alone never means "book".
for line in ('e2e4 e7e5 g1f3 b8c6 f1b5 a7a6', 'e2e4 e7e5 g1f3 b8c6 f1c4 f8c5',
             'e2e4 c7c5 g1f3 d7d6 d2d4 c5d4 f3d4', 'e2e4 e7e6 d2d4 d7d5',
             'e2e4 c7c6 d2d4 d7d5', 'd2d4 d7d5 c2c4 e7e6',
             'd2d4 g8f6 c2c4 e7e6 b1c3 f8b4', 'c2c4 e7e5', 'g1f3 d7d5'):
    board = chess.Board()
    for uci in line.split():
        BOOK.add((' '.join(board.fen().split()[:4]), uci)); board.push_uci(uci)


def close_engine():
    global ENGINE
    if ENGINE is not None:
        try: ENGINE.quit()
        except Exception: pass
        ENGINE = None


atexit.register(close_engine)


def classify(loss, brilliant=False):
    if loss >= 200: return 'blunder'
    if brilliant and loss <= 15: return 'brilliant'
    return 'good' if loss <= 50 else 'average'


def review(board, move):
    # The cache includes the move history (repetition affects evaluation).
    return cached_review(board.root().fen(), tuple(m.uci() for m in board.move_stack), move.uci())


@lru_cache(maxsize=4096)
def cached_review(root, history, uci, include_book=False):
    global ENGINE
    board = chess.Board(root)
    for previous in history: board.push_uci(previous)
    move = chess.Move.from_uci(uci)
    book = (' '.join(board.fen().split()[:4]), uci) in BOOK
    if book and not include_book:
        return {'category': 'book', 'source': 'local_opening_repertoire'}
    if not stockfish_path():
        return {'category': 'unavailable', 'reason': 'Stockfish unavailable'}
    with LOCK:
        try:
            if ENGINE is None:
                ENGINE = chess.engine.SimpleEngine.popen_uci(stockfish_path(), timeout=3)
                ENGINE.configure({'Threads': 1, 'Hash': 32})
            color = board.turn
            before = ENGINE.analyse(board, chess.engine.Limit(time=.08), multipv=2)
            best = before[0]['score'].pov(color).score(mate_score=100000)
            candidate = before[0].get('pv', [None])[0]
            suggestion = None
            if candidate and candidate in board.legal_moves:
                preview = board.copy(stack=False)
                preview.push(candidate)
                suggestion = dict(uci=candidate.uci(), san=board.san(candidate),
                                  fen=preview.fen(), is_check=preview.is_check())
            moved = board.piece_at(move.from_square)
            captured = board.piece_at(move.to_square)
            board.push(move)
            if board.is_game_over():
                result = board.result()
                after = 0 if result == '1/2-1/2' else (100000 if (result == '1-0') == color else -100000)
            else:
                after = ENGINE.analyse(board, chess.engine.Limit(time=.08))['score'].pov(color).score(mate_score=100000)
            loss = max(0, best - after)
            # Conservative estimate: a uniquely strong move offering valuable material.
            attackers = board.attackers(not color, move.to_square)
            sacrifice = moved and moved.piece_type not in (chess.PAWN, chess.KING) and any(
                VALUES[board.piece_type_at(square)] < VALUES[moved.piece_type] for square in attackers)
            gap = best - before[1]['score'].pov(color).score(mate_score=100000) if len(before) > 1 else 0
            brilliant = bool(sacrifice and gap >= 50 and after >= -50 and
                             VALUES[moved.piece_type] > (VALUES[captured.piece_type] if captured else 0) and
                             before[0].get('pv', [None])[0] == move)
            if candidate == move:
                loss = 0
            return dict(category='book' if book else classify(loss, brilliant),
                        loss_cp=loss, source='stockfish_estimate', best=suggestion,
                        white_cp=after if color else -after,
                        before_cp=best if color else -best)
        except (chess.engine.EngineError, TimeoutError, OSError, KeyError, IndexError, TypeError):
            close_engine()
            return {'category': 'unavailable', 'reason': 'Analysis unavailable'}
        finally:
            # python-chess owns a non-daemon event-loop thread: always close it.
            close_engine()

# Analysis has a bounded queue and a daemon worker, never blocks game responses.
import queue
from collections import OrderedDict
JOBS = queue.Queue(maxsize=64)
RESULTS = OrderedDict()
PENDING = set()
STATE_LOCK = threading.Lock()
WORKER_STARTED = False


def _review_worker():
    while True:
        key = JOBS.get()
        try:
            result = cached_review(*key)
        except Exception:
            result = {'category': 'unavailable', 'reason': 'Analysis failed'}
        with STATE_LOCK:
            RESULTS[key] = result
            RESULTS.move_to_end(key)
            while len(RESULTS) > 4096:
                RESULTS.popitem(last=False)
            PENDING.discard(key)
        JOBS.task_done()


def review_async(board, move, detailed=False):
    global WORKER_STARTED
    book = (' '.join(board.fen().split()[:4]), move.uci()) in BOOK
    if book and not detailed:
        return {'category': 'book', 'source': 'local_opening_repertoire'}
    key = (board.root().fen(), tuple(m.uci() for m in board.move_stack), move.uci())
    if book:
        key += (True,)
    with STATE_LOCK:
        if key in RESULTS:
            RESULTS.move_to_end(key)
            return RESULTS[key]
        if not WORKER_STARTED:
            threading.Thread(target=_review_worker, daemon=True, name='move-review').start()
            WORKER_STARTED = True
        if key not in PENDING:
            try:
                JOBS.put_nowait(key)
                PENDING.add(key)
            except queue.Full:
                pass  # Next board poll retries; gameplay never waits for analysis.
    return {'category': 'pending'}
