from unittest.mock import Mock, patch
import chess
import pytest
import torch
from ChessAI import ChessAI
from lichess_bot import search_plan, Runner


@pytest.mark.parametrize('color', [True, False])
def test_clock_lead(color):
    mine, rival = ('wtime', 'btime') if color else ('btime', 'wtime')
    state = {mine:180000, rival:180000, 'winc':2000, 'binc':2000}
    base, depth, sims = search_plan(state, color, 3, 4000)
    assert (depth, sims) == (3, 4000)
    state[rival] = 90000
    assert search_plan(state, color, 3, 4000)[1:] == (5, 6000)
    state[rival] = 10000
    budget, depth, sims = search_plan(state, color, 3, 4000)
    assert budget == pytest.approx(base + 6)
    assert (depth, sims) == (7, 8000)
    state['winc'] = state['binc'] = 60000
    assert search_plan(state, color, 3, 4000)[1:] == (3, 4000)
    state[mine] = 1000
    assert search_plan(state, color, 3, 4000) == (.1, 3, 4000)


def test_runner_applies_clock_plan():
    api, bot = Mock(), Mock()
    api.stream.return_value = iter([
        dict(type='gameFull', white={'id':'me'}, state=dict(status='started', moves='',
             wtime=180000, btime=10000, winc=2000, binc=2000)),
        dict(type='gameState',status='mate')])
    bot.mcts.last_mate = None
    bot.mcts.search.return_value = chess.Move.from_uci('e2e4')
    Runner(api, bot, 'me').game('id')
    kwargs = bot.mcts.search.call_args.kwargs
    assert kwargs['simulations'] == 8000 and kwargs['mate_depth'] == 7


def test_timeout_in_deeper_iteration_restores_stack_and_best_move():
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = Mock(return_value=torch.zeros(1))
    def moves(b, *_):
        legal = list(b.legal_moves)
        return legal, legal[:2]
    bot._get_legal_and_top_model_moves = moves
    second = list(board.legal_moves)[1]
    bot._predict_policy_and_value = lambda b, _: (None, float(b.move_stack[0] == second))
    with patch('ChessAI.forced_mate', return_value=None), patch('ChessAI.time.monotonic',
            side_effect=lambda: 2 if len(board.move_stack) >= 3 else 0):
        move = bot.get_best_move_from_model(board, top_n=2, depth=7, deadline=1)
    assert move == second and bot.last_depth == 2
    assert board.fen() == chess.STARTING_FEN and not board.move_stack
