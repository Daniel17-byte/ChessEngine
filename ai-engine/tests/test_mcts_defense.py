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
                assert len(check.call_args.args[2]) == 5
                assert engine._run_simulations.call_args.args[3] < check.call_args.args[3] < deadline


def test_full_search_checks_five_then_deepens_three():
    b = chess.Board()
    stats = {}
    moves = list(b.legal_moves)[:5]
    with patch('search.mcts_defense.Search.run', return_value=(0., None)) as run:
        assert review(neutral(), b, moves, time.monotonic()+2, stats) == moves[0]
    assert stats['top_n'] == 5 and stats['depth'] == 5
    assert run.call_count == 5 + 5 + 3 + 3


def test_odonata_pawn_recovery_outside_shortlist():
    from search.mcts_defense import pawn_options
    b = chess.Board('6k1/2p3pp/1b2p3/3pPq2/3P1P2/4B2P/rP3PK1/3Q2R1 b - - 0 27')
    moves = [b.parse_san(m) for m in ('h6', 'g6', 'Ra8')]
    recovery = b.parse_san('Rxb2')
    candidates, changes = pawn_options(b, moves, time.monotonic()+1)
    assert recovery in candidates and changes[recovery] == 100
    assert changes[moves[0]] == 0 and not b.move_stack


@pytest.mark.parametrize('compensation,save', [(0., True), (.15, False)])
def test_pawn_loss_requires_close_scores(compensation, save):
    b = chess.Board()
    moves = [b.parse_san(m) for m in ('e4', 'd4', 'c4')]
    values = {moves[0]: compensation, moves[1]: 0., moves[2]: -.3}
    changes = {moves[0]: -100, moves[1]: 0, moves[2]: 0}
    def score(search, depth):
        return values[search.board.peek()], None
    stats = {}
    with patch('search.mcts_defense.pawn_options', return_value=(moves, changes)), patch(
            'search.mcts_defense.Search.run', score):
        result = review(neutral(), b, moves, time.monotonic()+2, stats)
    assert result == moves[int(save)]
    assert stats['pawn_override'] == save


def test_q_candidate_outside_top_five_is_reviewed():
    b = chess.Board()
    m = neutral()
    m.draw_on_threefold = True
    root = m._acquire_root(b)
    root.visit_count = 210
    for child, n in zip(root.children, (60,50,40,30,20,10)):
        child.visit_count = n
    root.children[5].total_value = 3
    m._run_simulations = Mock(return_value=210)
    with patch('search.mcts.review', side_effect=lambda e,b,m,d,s:m[0]) as check:
        m.search(b, deadline=time.monotonic()+3)
    assert check.call_args.args[2] == [n.move for n in root.children[:6]]
