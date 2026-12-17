from unittest.mock import Mock
import chess
import pytest
from core.chess_ai import ChessAI
from search.alpha_beta import Search


def branches(board, ply):
    return list(board.legal_moves)[:3]


@pytest.mark.parametrize('previous', [-.95,.95])
def test_window_failure_is_researched(previous):
    b = chess.Board()
    def evaluate(board):
        return (board.peek().to_square - 32) / 100
    search = Search(b, branches, evaluate)
    full = Search(b, branches, evaluate).run(4)
    assert search.iteration(4, previous)[0] == full[0]
    assert search.stats['retries'] == 1
    assert search.stats['hits'] > 0
    assert search.table[search.key(0)][2] == 'exact'
    assert search.killers and search.history
    assert not b.move_stack


def test_repetition_and_timeout_restore_position():
    board = chess.Board()
    for _ in range(2):
        for move in 'g1f3 g8f6 f3g1 f6g8'.split():
            board.push_uci(move)
    assert Search(board, branches, lambda b: 1).run(3) == (0.,None)
    board.pop()
    stack = board.move_stack.copy()
    search = Search(board, branches, Mock(side_effect=TimeoutError))
    with pytest.raises(TimeoutError):
        search.run(2)
    assert board.move_stack == stack and search.key(0) not in search.table


def test_minimax_avoids_poisoned_pawn_at_depth_one():
    b = chess.Board('4k3/8/2p5/3p4/8/8/8/3QK3 w - - 0 1')
    bot = ChessAI.__new__(ChessAI)
    bot.is_white = True
    assert bot.select_move_minimax(b,1) != chess.Move.from_uci('d1d5')
    assert not b.move_stack


def test_local_policy_and_search_are_distinct():
    bot = ChessAI.__new__(ChessAI)
    b = chess.Board()
    bot.opening_config = ('off',8)
    bot.get_best_move_from_model = Mock()
    bot.select_move(b,'model',depth=3)
    bot.get_best_move_from_model.assert_called_once_with(b,top_n=3,depth=3)
    bot._predict_policy = Mock(return_value=None)
    bot._top_legal_model_moves = Mock(return_value=([],[b.parse_san('e4')]))
    assert bot.select_move(b,'pure_model') == b.parse_san('e4')
    assert bot.get_best_move_from_model.call_count == 1


def test_hybrid_shortlist_can_override_policy(monkeypatch):
    board = chess.Board()
    bot = ChessAI.__new__(ChessAI)
    bot.opening_config = ('off',8)
    bot.mcts = Mock()
    choice = board.parse_san('e4')
    bot.mcts.shortlist.return_value = [choice,board.parse_san('d4')]
    bot._predict_policy = Mock(return_value=None)
    bot._get_legal_and_top_model_moves = lambda b, *_: (list(b.legal_moves),list(b.legal_moves)[:3])
    bot._predict_policy_and_value = lambda b, _: (None,float(b.move_stack[0]==choice))
    assert bot.select_move(board,'hybrid',depth=2) == choice
    assert not board.move_stack


@pytest.mark.parametrize("line,value", [("e4", -.8), ("e4 e5", .8)])
def test_verified_null_cutoff(line, value):
    board = chess.Board()
    search = Search(board, branches, lambda b: value)
    for san in line.split():
        board.push_san(san)
    before = board.fen(), board.move_stack.copy()
    _, move = search.run(4, 0., 1e-12, pv=False)
    assert search.stats["null_cutoffs"] == 1
    assert (board.fen(), board.move_stack) == before
    assert move in board.legal_moves


def test_null_requires_real_move_and_restores_on_timeout():
    board = chess.Board()
    search = Search(board, branches, Mock(side_effect=TimeoutError))
    board.push_san("e4")
    before = board.fen(), board.move_stack.copy()
    with pytest.raises(TimeoutError):
        search.run(4, 0., 1e-12, pv=False)
    assert (board.fen(), board.move_stack) == before
    search.evaluate = lambda b: -.8 if chess.Move.null() in b.move_stack else .8
    assert search.run(4, 0., 1e-12, pv=False)[0] > 0
    assert search.stats["null_rejected"] == 1
    assert (board.fen(), board.move_stack) == before


def test_null_guards_and_check_extension():
    board = chess.Board()
    search = Search(board, branches, lambda b: 0.)
    assert not search.null_safe(5, 0, 0.)
    assert not search.null_safe(5, 1, 10.)
    board.set_fen("7k/8/8/8/8/8/P7/K7 w - - 0 1")
    assert not search.null_safe(5, 1, 0.)
    board.set_fen("7k/8/8/8/8/8/8/K6R b - - 0 1")
    search = Search(board, branches, lambda b: 0.)
    assert search.run(0)[1] in board.legal_moves
    assert search.stats["check_extensions"] == 1


def test_order_cache_reuses_shortlist_across_depths():
    board = chess.Board()
    shortlist = Mock(side_effect=branches)
    search = Search(board, shortlist, lambda b: 0.)
    search.run(1)
    search.run(2)
    assert search.stats['order_hits'] == 1
    assert sum(call.args[1] == 0 for call in shortlist.call_args_list) == 1
    assert not board.move_stack
