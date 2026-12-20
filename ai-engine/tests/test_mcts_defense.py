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
                assert len(check.call_args.args[2]) == 8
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
    assert check.call_args.args[2] == [n.move for n in root.children[:8]]


def test_mixed_review_seven_plies_only_when_complete():
    engine = neutral()
    engine.review_model = Mock()
    engine.last_review = {}
    b = chess.Board()
    moves = list(b.legal_moves)[:5]
    with patch('search.mcts_defense.Search.run', return_value=(0., None)):
        assert engine.review_candidates(b, moves, time.monotonic()+2) == moves[0]
    assert engine.last_review['depth'] == 7
    assert engine.last_review['backend'] == 'coreml'


def test_mixed_inference_failure_keeps_tree_and_retries():
    import torch
    import numpy as np
    b = chess.Board()
    moves = list(b.legal_moves)
    model = Mock(return_value=(torch.zeros(1,20),torch.zeros(1,1)))
    engine = MCTS(model, torch.device('cpu'), {m.uci():i for i,m in enumerate(moves)},
                  [], lambda _:np.zeros((18,8,8),dtype=np.float32))
    engine.last_review = {}
    engine.review_model = Mock(side_effect=RuntimeError('test error'))
    root = engine._acquire_root(b)
    result = engine.review_candidates(b,moves[:3],time.monotonic()+.2)
    assert result in moves and engine._root is root
    assert engine.review_model is None and engine.last_review['backend']=='cpu'
    assert not b.move_stack


def test_mixed_review_keeps_private_predictions():
    engine = neutral()
    engine.last_review = {}
    engine.review_model = Mock()
    b = chess.Board()
    engine._store('old', 1)
    def inspect(worker, board, moves, deadline, stats):
        assert worker.model is engine.review_model and worker._review_base['old']==1
        worker._store('private', 2)
        return moves[0]
    with patch('search.mcts.review', inspect):
        engine.review_candidates(b,list(b.legal_moves),time.monotonic()+1)
    assert engine._cache == {'old':1}


def test_mixed_shallow_override_needs_confirmation():
    b = chess.Board()
    moves = list(b.legal_moves)[:3]
    engine = neutral()
    engine.review_model = Mock()
    engine.last_review = {}
    with patch('search.mcts_defense.Search.run',
               side_effect=[(0.,None),(.52,None),(.1,None),TimeoutError]):
        assert engine.review_candidates(b, moves, time.monotonic()+1) == moves[0]
    assert engine.last_review['depth'] == 2


def test_quiet_knight_fork_rhcQHj0Q():
    from search.mcts_defense import knight_fork
    board = chess.Board('r1b5/2b1rkpp/pp3p2/8/1N1R4/2P1B3/PP3PPP/4R1K1 b - - 4 21')
    board.push_san('Bb7')
    assert knight_fork(board, board.parse_san('Nd5'))
    assert not knight_fork(board, board.parse_san('Nc2'))


def test_low_prior_free_queen_is_taken_after_confirmation():
    b = chess.Board('6k1/5ppp/8/8/3q4/2P5/5PPP/6K1 w - - 0 1')
    capture = b.parse_san('cxd4')
    moves = [m for m in b.legal_moves if m != capture][:5]
    stats = {}
    with patch('search.mcts_defense.Search.run', return_value=(0., None)):
        assert review(neutral(), b, moves, time.monotonic()+2, stats) == capture
    assert stats['material'][capture.uci()] == 900
    assert stats['reason'] == 'material'
    assert not b.move_stack


def test_tactical_pool_scans_both_sides_without_mutating_board():
    from search.mcts_defense import tactical_pool
    b = chess.Board('6k1/5ppp/8/8/R2q4/2P5/5PPP/6K1 w - - 0 1')
    capture = b.parse_san('cxd4')
    ranked = [m for m in b.legal_moves if m != capture] + [capture]
    stats = {}
    before = b.fen()
    pool = tactical_pool(b, ranked, time.monotonic()+1, stats)
    assert capture in pool and len(pool) == stats["target_n"]
    assert stats['threats']['d4a4'] == 500
    assert stats["threats"]["d4c3"] == 100
    assert b.fen() == before and not b.move_stack


def test_lone_horizon_reversal_does_not_discard_rook():
    b = chess.Board('6k1/5ppp/8/8/3r4/2P5/5PPP/6K1 w - - 0 1')
    moves = [b.parse_san('cxd4'), b.parse_san('h3')]
    def score(search, depth):
        return (.36 if depth == 3 and search.board.peek() == moves[1] else 0.), None
    with patch('search.mcts_defense.Search.run', score):
        assert review(neutral(), b, moves, time.monotonic()+2, {}) == moves[0]


@pytest.mark.parametrize('q, take', [(-.72, True), (-.85, False)])
def test_supported_rook_capture_requires_close_tree_values(q, take):
    b = chess.Board('6k1/5ppp/8/8/3r4/2P5/5PPP/6K1 w - - 0 1')
    moves = [b.parse_san('h3'), b.parse_san('cxd4')]
    stats = {'root': {'h2h3': (6000, -.68), 'c3d4': (1100, q)}}
    def score(search, depth):
        return (-.19 if search.board.peek() == moves[1] else 0.), None
    with patch('search.mcts_defense.Search.run', score):
        assert review(neutral(), b, moves, time.monotonic()+2, stats) == moves[int(take)]


@pytest.mark.parametrize('fen,san,net', [
    ('r3k3/5ppp/8/1N6/8/8/5PPP/6K1 w - - 0 1', 'Nc7+', 500),
    ('r2qk3/5ppp/8/1N6/8/8/5PPP/6K1 w - - 0 1', 'Nc7+', 0),
    ('6k1/5ppp/8/2n1n3/8/3P4/5PPP/7K w - - 0 1', 'd4', 220),
    ('6k1/5ppp/8/2q1r3/8/3P4/5PPP/6K1 w - - 0 1', 'd4', 0),
])
def test_forks_verify_defenses_even_outside_top_five(fen, san, net):
    from search.mcts_defense import tactical_pool
    b = chess.Board(fen)
    move = b.parse_san(san)
    ranked = [m for m in b.legal_moves if m != move] + [move]
    stats = {}
    pool = tactical_pool(b, ranked, time.monotonic()+1, stats)
    assert stats['forks'].get(move.uci(), 0) == net
    if net:
        assert move in pool
    assert b.fen() == fen and not b.move_stack


def test_rook_sacrifice_opens_attack_7thrmyxk():
    from search.mcts_defense import counterplay
    b = chess.Board('r4k2/pp1bpp2/3p2p1/5N1R/4P3/2b1BP2/P1P5/1K4R1 b - - 0 27')
    assert counterplay(b, b.parse_san('gxh5'), time.monotonic()+1) == 'king_pressure'
    assert not b.move_stack


def test_adaptive_width_phase_and_clock_priority():
    from search.mcts_defense import adaptive_width
    b = chess.Board()
    sac = {'a1a2': ['king_sacrifice']}
    assert adaptive_width(b, {}) == (8, 'quiet')
    b.fullmove_number = 15
    assert adaptive_width(b, {}) == (12, 'middlegame')
    assert adaptive_width(b, {}, post_book=True) == (16, 'post_book')
    assert adaptive_width(b, sac) == (18, 'sacrifice')
    assert adaptive_width(b, sac, clock_ms=14999) == (6, 'time_pressure')
    assert adaptive_width(b, sac, clock_ms=4999) == (4, 'time_pressure')
    end = chess.Board('6k1/5ppp/8/8/8/8/5PPP/6K1 w - - 0 1')
    assert adaptive_width(end, {}) == (6, 'endgame')
    check = chess.Board('4k3/8/8/8/8/8/4r3/4K3 w - - 0 1')
    assert adaptive_width(check, {}) == (16, 'king_defense')


def test_progressive_review_keeps_last_ranked_winner():
    b = chess.Board()
    moves = list(b.legal_moves)[:18]
    stats = {'backend': 'coreml'}
    def score(search, depth):
        return (.6 if search.board.peek() == moves[-1] else 0.), None
    with patch('search.mcts_defense.Search.run', score):
        result = review(neutral(), b, moves, time.monotonic()+2, stats)
    assert result == moves[-1]
    assert stats['widths'] == [18, 10, 6, 3, 2, 2]


def test_short_review_narrows_early_without_losing_supported_capture():
    b = chess.Board()
    moves = list(b.legal_moves)[:12]
    capture = moves[8]
    stats = {'root': {capture.uci(): (100, -.2)}}
    with patch('search.mcts_defense.pawn_options', return_value=(moves, {capture: 500})), patch(
            'search.mcts_defense.Search.run', return_value=(0., None)):
        review(neutral(), b, moves, time.monotonic()+.45, stats)
    assert stats['widths'] == [12, 10, 3, 3]
    assert capture.uci() in stats['scores']


def test_initiative_does_not_displace_advanced_passed_pawn():
    from search.mcts_defense import advanced_passer, tactical_pool
    board = chess.Board('8/8/5k1p/6pP/1R4P1/1p2KP2/8/1r6 b - - 0 43')
    pawn, check = (board.parse_uci(m) for m in ('b3b2', 'b1e1'))
    assert advanced_passer(board, pawn)
    ranked = [m for m in board.legal_moves if m != pawn] + [pawn]
    assert pawn in tactical_pool(board, ranked, time.monotonic()+1, {})
    with patch('search.mcts_defense.Search.run', return_value=(0., None)):
        assert review(neutral(), board, [pawn, check], time.monotonic()+1,
                      {'attacks': {check.uci(): 3}}) == pawn


def test_shallow_review_needs_support_against_strong_vote():
    board = chess.Board()
    first, second = [board.parse_san(m) for m in ('e4', 'd4')]
    stats = {'root': {'e2e4': (120, .5), 'd2d4': (10, .1)}}
    with patch('search.mcts_defense.Search.run',
               side_effect=[(0.,None),(.52,None),TimeoutError]):
        assert review(neutral(), board, [first, second], time.monotonic()+1, stats) == first


def test_short_review_narrows_after_first_complete_pass():
    board = chess.Board()
    moves = list(board.legal_moves)[:8]
    stats = {}
    with patch('search.mcts_defense.Search.run', return_value=(0., None)):
        review(neutral(), board, moves, time.monotonic()+.2, stats)
    assert stats['widths'][:2] == [8, 5]
