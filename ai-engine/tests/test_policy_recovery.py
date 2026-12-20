from unittest.mock import Mock
from types import SimpleNamespace
import time

import chess
import pytest
import torch

from core.chess_ai import ChessAI, move_list, inference_policy
from search.mcts import MCTS
from search.policy_recovery import emergency_move

PROMOTION = '4r2k/3P2pp/8/8/8/8/5PPP/6K1 w - - 0 1'


def test_complete_standard_policy_and_preserve_trained_indices():
    assert len(inference_policy.mapping) == 1968
    assert all(inference_policy.mapping[u] == i for i, u in enumerate(move_list))
    assert {m.uci() for m in inference_policy.extra} == {'d7e8'+p for p in 'qrbn'}
    assert len(set(inference_policy.mapping.values())) == 1968


@pytest.mark.parametrize('pure_python', [False, True])
def test_missing_promotions_in_both_searches(pure_python):
    b = chess.Board(PROMOTION)
    bot = ChessAI.__new__(ChessAI)
    bot.move_to_idx = dict(zip(move_list, range(len(move_list))))
    bot.mcts = MCTS(Mock(side_effect=lambda x: torch.zeros(len(x), len(move_list))), torch.device('cpu'),
                    inference_policy.mapping, move_list, lambda b: torch.zeros(18,8,8).numpy())
    bot.mcts.extension = inference_policy
    if pure_python:
        bot.mcts.move_index = None
    original = torch.zeros(len(move_list))
    legal, top = bot._top_legal_model_moves(b, original, 100)
    assert set(legal) == set(top)
    assert top[0].uci() in ('d7e8q', 'd7e8r')
    bot.mcts._evaluate_batch([(b, 'test')])
    probs, _ = bot.mcts._cache['test']
    assert all(probs[m] > 0 for m in inference_policy.extra)
    assert sum(probs.values()) == pytest.approx(1)
    assert b.fen() == PROMOTION and not b.move_stack


def test_emergency_order_and_deadline(caplog):
    b = chess.Board(PROMOTION)
    assert b.san(emergency_move(b, 'test')) in ('dxe8=Q#', 'dxe8=R#')
    b = chess.Board()
    first, second = b.parse_san('e4'), b.parse_san('c4')
    child = SimpleNamespace(move=first, visit_count=10, prior=.1)
    assert emergency_move(b, 'test', children=[child], policy={second: 1}) == first
    assert emergency_move(b, 'test', policy={second: 1}) == second
    assert len({emergency_move(b, 'test', time.monotonic()-1) for _ in range(5)}) == 1
    assert 'EMERGENCY_FALLBACK' in caplog.text and b.fen() in caplog.text
    assert not b.move_stack


def test_emergency_static_prefers_free_queen():
    b = chess.Board('6k1/5ppp/8/8/3q4/2P5/5PPP/6K1 w - - 0 1')
    assert emergency_move(b, 'test') == b.parse_san('cxd4')
    assert not b.move_stack


def test_mcts_no_choice_uses_static_without_rng(caplog):
    b = chess.Board('6k1/5ppp/8/8/3q4/2P5/5PPP/6K1 w - - 0 1')
    engine = MCTS(Mock(), torch.device('cpu'), {}, [], None)
    engine._store(engine._position_key(b), ({}, 0.))
    assert engine.search(b, simulations=0) == b.parse_san('cxd4')
    assert 'reason=no_mcts_choice' in caplog.text


def test_no_legal_moves_and_unchanged_ordinary_policy():
    b = chess.Board(PROMOTION)
    b.push_san('dxe8=Q#')
    assert emergency_move(b, 'terminal') is None
    original = torch.zeros(len(move_list))
    assert inference_policy.extend(chess.Board(), original) is original
