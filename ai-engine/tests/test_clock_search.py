from unittest.mock import Mock, patch
import chess
import pytest
import torch
from core.chess_ai import ChessAI
from integrations.lichess.lichess_bot import search_plan, Runner


@pytest.mark.parametrize('color', [True, False])
def test_clock_lead(color):
    mine, rival = ('wtime', 'btime') if color else ('btime', 'wtime')
    state = {mine:180000, rival:180000, 'winc':2000, 'binc':2000}
    base, depth, sims = search_plan(state, color, 3, 4000)
    assert (depth, sims) == (3, 4000)
    state[rival] = 90000
    assert search_plan(state, color, 3, 4000)[1:] == (6, 7200)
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
    with patch('core.chess_ai.forced_mate', return_value=None), patch('core.chess_ai.time.monotonic',
            side_effect=lambda: 2 if len(board.move_stack) >= 3 else 0):
        move = bot.get_best_move_from_model(board, top_n=2, depth=7, deadline=1)
    assert move == second and bot.last_depth == 2
    assert board.fen() == chess.STARTING_FEN and not board.move_stack


def test_adaptive_root_can_find_fifth_move_without_widening_entire_tree():
    from core.chess_ai import adaptive_widths
    assert [adaptive_widths(t) for t in (.5, 1, 4, 9)] == [(3,3),(4,3),(5,4),(7,4)]
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = Mock(return_value=torch.zeros(1))
    seen = set()
    def moves(b, pred, width, cache):
        seen.add((len(b.move_stack), width))
        legal = list(b.legal_moves)
        return legal, legal[:width]
    bot._get_legal_and_top_model_moves = moves
    fifth = list(board.legal_moves)[4]
    def evaluation(b, cache):
        score = float(b.move_stack[0] == fifth)
        return None, score if b.turn else -score
    bot._predict_policy_and_value = evaluation
    with patch('core.chess_ai.time.monotonic', return_value=0):
        move = bot.get_best_move_from_model(board, top_n=3, depth=3, deadline=5)
    assert move == fifth and bot.last_widths == (5,4)
    assert (1,4) in seen and (2,3) in seen
    assert not board.move_stack


def test_conversion_preference_is_bounded():
    from core.chess_ai import conversion_value
    assert conversion_value(.85, 5, 5) > conversion_value(.86, 5, 2)
    assert conversion_value(.99, 5, -4) > conversion_value(.85, 5, 5)
    assert conversion_value(.5, -2, -4) == .5
    assert conversion_value(-.4, 5, 3) == -.4


def test_blitz_trace_retains_depth_until_clocks_converge():
    extra = 0
    for own, rival, expected in [
        (187070,144090,7), (187770,139070,7), (193700,123470,8),
        (194280,119490,8), (190980,118660,8), (185400,117320,8),
        (186080,115260,8), (178960,113670,8), (150000,120000,7),
        (135000,120000,7), (128000,120000,5), (120000,120000,5)]:
        state = dict(wtime=own, btime=rival, winc=2000, binc=2000)
        budget, depth, _ = search_plan(state, True, 5, 4000, previous_extra=extra)
        assert depth == expected
        assert budget <= (own - 500) / 5000
        extra = depth - 5


def test_spare_time_extends_only_when_enabled():
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot._predict_policy = Mock(return_value=torch.zeros(1))
    bot._predict_policy_and_value = lambda *_: (None, .0)
    def moves(b, *_):
        legal = list(b.legal_moves)
        return legal, legal[:2]
    bot._get_legal_and_top_model_moves = moves
    with patch('core.chess_ai.time.monotonic', return_value=0):
        for enabled, target in [(True,5),(False,3)]:
            move = bot.get_best_move_from_model(board, top_n=3, depth=3,
                                                 deadline=10, extend_search=enabled)
            assert move in board.legal_moves
            assert bot.last_depth == bot.last_target == target
            assert not board.move_stack
