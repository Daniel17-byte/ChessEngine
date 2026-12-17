from unittest.mock import Mock
import chess
import pytest
import torch

from core.chess_ai import ChessAI
from integrations.lichess.lichess_bot import choose_move
from search import endgames
from search.repetition import tactical_choice

FINAL = '8/8/8/8/6k1/5p2/6p1/6K1 b - - 1 74'


@pytest.mark.parametrize('strategy', ['model', 'hybrid', 'mcts'])
@pytest.mark.parametrize('covered', [False, True])
def test_expired_clock_avoids_pat(strategy, covered, monkeypatch):
    board = chess.Board(FINAL)
    if not covered:
        monkeypatch.setattr(endgames, 'tables', lambda: None)
    elif endgames.table_value(board) != 1:
        pytest.skip('KPPvK unavailable')
    bot = ChessAI.__new__(ChessAI)
    from search.mcts import MCTS
    pat = board.parse_san('Kg3')
    bot.move_to_idx = {pat.uci(): 0}
    bot._predict_policy = Mock(return_value=torch.tensor([10.]))
    bot.mcts = MCTS(Mock(), 'cpu', bot.move_to_idx, [], None)
    bot.mcts.draw_on_threefold = True
    bot.mcts._store(bot.mcts._position_key(board), ({pat: 1.}, 0.))
    bot.mcts._run_simulations = Mock(return_value=0)
    move = choose_move(bot, board, strategy, depth=5, deadline=0)
    assert move in board.legal_moves and move not in (pat, board.parse_san('f2+'))
    assert board.fen() == FINAL
    if covered:
        bot._predict_policy.assert_not_called()
        bot.mcts._run_simulations.assert_not_called()
        board.push(move)
        assert endgames.table_value(board) == -1


def test_sacrifice_for_mate_survives_material_guard():
    board = chess.Board('5r1k/6pp/7N/3Q4/8/8/8/K7 w - - 0 1')
    move = board.parse_san('Qg8+')
    assert tactical_choice(board, move, lambda: list(board.legal_moves)) == move
    board.push(move)
    board.push_san('Rxg8')
    board.push_san('Nf7#')
    assert board.is_checkmate()


def test_queen_giveaway_without_tables(monkeypatch):
    monkeypatch.setattr(endgames, 'tables', lambda: None)
    board = chess.Board('8/5ppk/8/8/8/1K6/4q3/8 b - - 0 62')
    bad = board.parse_san('Qb2+')
    safe = board.parse_san('f6')
    assert tactical_choice(board, bad, lambda: [bad, safe]) == safe
    assert not board.move_stack


def test_promotion_must_not_mask_a_hanging_queen():
    board = chess.Board('8/5pk1/6p1/8/8/K3p3/1R1p2q1/8 b - - 1 59')
    promotion = board.parse_san('d1=Q')
    check = board.parse_san('Qa8+')
    assert tactical_choice(board, promotion, lambda: [promotion]) == check
    assert not board.move_stack
