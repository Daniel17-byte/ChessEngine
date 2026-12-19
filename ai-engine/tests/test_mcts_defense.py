import threading
import time
from unittest.mock import Mock, patch

import chess
import pytest

from search.mcts import MCTS
from search.mcts_defense import pressure, review


def neutral():
    engine = MCTS(Mock(), 'cpu', {}, [], None)
    def predict(items):
        for board, key in items:
            engine._store(key, ({m: .01 for m in board.legal_moves}, 0.))
    engine._evaluate_batch = predict
    return engine


def test_low_prior_mating_reply_overturns_vote():
    board = chess.Board('r4r1k/1ppq2p1/1pnp1nQp/4pN2/4P3/3PB2P/PPP2RP1/R5K1 b - - 11 18')
    before = board.fen()
    moves = [board.parse_uci(m) for m in ('c6e7', 'h8g8')]
    assert pressure(board, chess.BLACK) >= 3
    stats = {}
    assert review(neutral(), board, moves, time.monotonic()+2, stats) == moves[1]
    assert stats['depth'] >= 2
    assert board.fen() == before and not board.move_stack


def test_partial_review_discarded_and_cancel_propagates():
    b = chess.Board()
    moves = list(b.legal_moves)[:3]
    engine = neutral()
    with patch('search.mcts_defense.Search.run', side_effect=[(-1., None), (1., None), TimeoutError]):
        assert review(engine, b, moves, time.monotonic()+1, {}) == moves[0]
    engine.cancel_event = threading.Event()
    engine.cancel_event.set()
    with pytest.raises(TimeoutError):
        review(engine, b, moves, time.monotonic()+1, {})
    assert not b.move_stack


def test_review_only_for_competitive_clock_with_reserve():
    for budget, expected in [(None, False), (.5, False), (5, True)]:
        engine = neutral()
        engine.draw_on_threefold = True
        engine._run_simulations = Mock(return_value=100)
        b = chess.Board()
        deadline = time.monotonic()+budget if budget else None
        with patch('search.mcts.review', side_effect=lambda e,b,m,d,s: m[0]) as check:
            engine.search(b, deadline=deadline)
            assert check.called == expected
            if expected:
                assert len(check.call_args.args[2]) == 3
                assert engine._run_simulations.call_args.args[3] < check.call_args.args[3] < deadline


def test_full_search_checks_five_then_deepens_three():
    b = chess.Board()
    stats = {}
    moves = list(b.legal_moves)[:5]
    with patch('search.mcts_defense.Search.run', return_value=(0., None)) as run:
        assert review(neutral(), b, moves, time.monotonic()+2, stats) == moves[0]
    assert stats['top_n'] == 5 and stats['depth'] == 5
    assert run.call_count == 5 + 5 + 3 + 3
