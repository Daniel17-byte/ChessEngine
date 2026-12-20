from unittest.mock import Mock, patch
import time
import chess
import pytest

from core.chess_ai import ChessAI
from integrations.lichess.lichess_bot import Runner, Ponder, choose_move


@pytest.mark.parametrize('strategy', ['model','mcts','hybrid'])
def test_real_ponder_isolation_and_exact_history(monkeypatch, strategy):
    monkeypatch.setenv('CHESS_INFERENCE_DEVICE','cpu')
    bot = ChessAI(default_strategy=strategy, shared_inference=True)
    bot.opening_config = ('off',8)
    runner = Runner(Mock(),bot,'test',strategy=strategy)
    board = chess.Board()
    board.push_san('e4')
    task = Ponder(runner,board,5,2,16)
    task.run()
    assert task.result and task.result[1]
    assert not bot.mcts._cache and not bot._recent_predictions
    assert board.ply()==1 and bot.mcts._root is None
    other = chess.Board(task.board.fen())
    assert task.consume(other,2,16) is None
    assert not bot._recent_predictions
    subtree = task.result[2].mcts._root
    move = task.consume(task.board.copy(),2,16)
    assert move in task.board.legal_moves
    if strategy == 'mcts':
        assert subtree is not None and bot.mcts._root is subtree
        assert bot.mcts._expected.peek() == move
        assert task.result[2].mcts._root is None
    assert not runner.api.request.called


def test_hybrid_skips_simulations_when_clock_is_low():
    bot = Mock(last_mate=None)
    board = chess.Board()
    choose_move(bot,board,'hybrid',deadline=time.monotonic()+.1)
    bot.mcts.shortlist.assert_not_called()
    assert bot.get_best_move_from_model.call_args.kwargs['shortlist'] is None


def test_ponder_never_submits_before_server_confirmation(monkeypatch):
    monkeypatch.setenv("CHESS_INFERENCE_DEVICE","cpu")
    api = Mock()
    bot = ChessAI(default_strategy='hybrid', shared_inference=True)
    bot.opening_config = ('off',8)
    runner = Runner(api,bot,'test',strategy='hybrid',depth=2,simulations=16,ponder_seconds=5)
    def events():
        state = dict(status='started',moves='',wtime=180000,btime=180000)
        yield dict(type='gameFull',white={'id':'test'},state=state)
        assert runner.current_ponder.done.wait(7)
        assert api.request.call_count == 1
        moves = ' '.join(m.uci() for m in runner.current_ponder.board.move_stack)
        yield dict(state,type='gameState',moves=moves)
        yield dict(type='gameState',status='mate')
    api.stream.return_value = events()
    with patch('integrations.lichess.lichess_bot.LOG.info') as log:
        runner.game('offline')
    runner.ponder_worker.join(2)
    assert api.request.call_count == 2
    assert any('ponder hit' in str(call) for call in log.call_args_list)
    assert not runner.ponder_worker.is_alive()


def test_multi_ponder_uses_secondary_line_while_worker_busy(monkeypatch):
    monkeypatch.setenv("CHESS_INFERENCE_DEVICE", "cpu")
    bot = ChessAI(default_strategy="mcts", shared_inference=True)
    bot.opening_config = ('off', 8)
    runner = Runner(Mock(), bot, 'test', strategy='mcts')
    board = chess.Board()
    board.push_san('e4')
    task = Ponder(runner, board, 7, 2, 16)
    until = []
    def search(worker, position, strategy, simulations, **kwargs):
        until.append(kwargs['deadline'])
        worker.last_book_move = None
        worker.mcts.last_simulations = simulations
        worker.mcts._store(position.peek(), ({}, 0.))
        return next(iter(position.legal_moves))
    with patch('integrations.lichess.lichess_bot.choose_move', side_effect=search):
        task.run()
    assert len(task.results) == 4 and max(until) <= task.until + .00001
    task.done.clear()
    second = list(task.results)[1]
    board.push(second)
    assert task.consume(board, 2, 16) in board.legal_moves
    assert list(bot.mcts._cache) == [second]
    assert not runner.api.request.called


def test_partial_line_only_warms_cache(monkeypatch):
    monkeypatch.setenv("CHESS_INFERENCE_DEVICE", "cpu")
    bot = ChessAI(default_strategy="mcts", shared_inference=True)
    bot.opening_config = ('off', 8)
    task = Ponder(Runner(Mock(), bot, 'test'), chess.Board(), 4, 2, 16)
    task.run()
    assert task.consume(task.board.copy(), 2, 5000) is None
    assert bot.mcts._cache


def test_incomplete_ponder_resumes_exact_tree_without_playing(monkeypatch):
    monkeypatch.setenv("CHESS_INFERENCE_DEVICE", "cpu")
    bot = ChessAI(default_strategy="mcts", shared_inference=True)
    bot.opening_config = ('off', 8)
    task = Ponder(Runner(Mock(), bot, 'test'), chess.Board(), 4, 2, 12000)

    def simulate(worker, board, strategy, simulations, **kwargs):
        worker.last_book_move = None
        move = worker.mcts.search(board, simulations=16, add_noise=False, mate_depth=1)
        worker.mcts.last_locked = False
        return move

    with patch('integrations.lichess.lichess_bot.choose_move', simulate):
        task.run()
    root = task.result[2].mcts._root
    assert root.visit_count == 16
    assert task.consume(task.board.copy(), 2, 12000) is None
    assert bot.mcts._root is root and task.result[2].mcts._root is None
    assert not bot.mcts.retain_root
    move = bot.mcts.search(task.board, simulations=8, add_noise=False, mate_depth=1)
    assert bot.mcts.last_reused == 16 and move in task.board.legal_moves
    assert bot.mcts._expected.peek() == move
