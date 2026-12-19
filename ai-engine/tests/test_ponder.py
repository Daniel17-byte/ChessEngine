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
