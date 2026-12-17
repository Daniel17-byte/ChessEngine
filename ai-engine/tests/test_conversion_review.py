from io import StringIO
from pathlib import Path
import time

import chess

from evaluation.benchmarks.replay_mistakes import cases
from search import opening_stats
from search.mate_search import forcing_mate
from search.repetition import verify_finish


def test_replay_preserves_history_and_saving_draw():
    rows = list(cases(Path(__file__).parents[1] / 'evaluation/benchmarks/mistakes.json'))
    assert len(rows) == 29
    _, board, original, target = next(row for row in rows if row[0] == 'B7nGcqys')
    history = board.move_stack.copy()
    board.push(original)
    assert board.can_claim_threefold_repetition()
    board.pop()
    for value, expected in ((.8, target), (-.8, original)):
        assert verify_finish(board, original, lambda: [original, target],
                             lambda b: value, None, {}) == expected
        assert board.move_stack == history


def test_extended_mate_expiry_and_board():
    board = chess.Board()
    for san in ('f3', 'e5', 'g4'):
        board.push_san(san)
    assert forcing_mate(board, 5, 0) is None
    move, length = forcing_mate(board, 1, time.monotonic()+1)
    assert length == 1 and board.san(move) == 'Qh4#'
    assert board.ply() == 3


def test_rated_book_dedup_and_isolation(monkeypatch):
    stream = StringIO(''.join(f'''[Event "rated bullet game"]
[GameId "{gid}"]
[White "Bot"]
[Black "Opponent"]
[WhiteElo "1800"]
[BlackElo "1800"]
[Result "1-0"]

1. e4 e5 1-0

''' for gid in (1, 1, 2, 3)))
    data = opening_stats.build(stream, 'bot')
    assert data['*'] == {'e2e4': .3333}
    monkeypatch.setattr(opening_stats, 'profiles', lambda: {'test': data})
    assert opening_stats.multiplier('other', None, 'e2e4') == 1
    assert opening_stats.multiplier('test', 'OPPONENT', 'e2e4') == 1.6
