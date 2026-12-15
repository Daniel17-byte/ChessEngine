from unittest.mock import Mock

import chess
import pytest
import torch

from core.chess_ai import ChessAI
from integrations.lichess.lichess_bot import choose_move
from search.mcts import MCTS
from search.repetition import protected_move

FEN = 'r4r1k/1ppq2p1/1pnp1nQp/4pN2/4P3/3PB2P/PPP2RP1/R5K1 b - - 11 18'


@pytest.mark.parametrize('remote', [True, False])
@pytest.mark.parametrize('strategy', ['model', 'mcts'])
def test_stop_mate_even_outside_first_choice(remote, strategy):
    board = chess.Board(FEN)
    blunder = chess.Move.from_uci('c6e7')
    defense = chess.Move.from_uci('h8g8')
    board.push(blunder)
    board.push_uci('g6g7')
    assert board.is_checkmate()
    board.pop()
    board.pop()
    bot = ChessAI.__new__(ChessAI)
    bot.move_to_idx = {blunder.uci(): 0, defense.uci(): 1}
    bot._predict_policy = Mock(return_value=torch.tensor([10., 0.]))
    bot.mcts = MCTS(Mock(), 'cpu', bot.move_to_idx, [], None)
    bot.mcts.draw_on_threefold = True
    bot.mcts._store(bot.mcts._position_key(board), ({blunder: .99, defense: .01}, 0.))
    bot.mcts._run_simulations = Mock(return_value=0)
    if remote:
        move = choose_move(bot, board, strategy, depth=1)
    else:
        move = bot.select_move(board, strategy, depth=1)
    assert move == defense
    assert board.fen() == FEN and not board.move_stack
    if strategy == 'mcts':
        assert bot.mcts._root.move == defense


def test_stalemate_when_ahead_and_expired_clock():
    board = chess.Board('7k/5K2/8/6Q1/8/8/8/8 w - - 0 1')
    pat = chess.Move.from_uci('g5g6')
    safe = chess.Move.from_uci('g5f6')
    board.push(pat)
    assert board.is_stalemate()
    board.pop()
    assert protected_move(board, pat, lambda: [safe]) == safe
    assert protected_move(board, pat, lambda: [safe], deadline=0) == pat
    assert protected_move(board, pat, lambda: []) == pat
