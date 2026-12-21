from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import chess
import numpy as np
import pytest
import torch

from search.mcts import MCTS
from search.shared_inference import SharedInference


def test_shared_predictions_order_cache_and_cancellation():
    def model(x):
        if x.min() < 0:
            raise ValueError('bad input')
        return x * 2, x + 1

    with SharedInference(model, 'cpu', capacity=2, cache_size=2) as queue:
        def predict(values, cancel=None):
            return queue.predict(values, np.array(values, dtype=np.float32), cancel)

        with ThreadPoolExecutor(2) as pool:
            outputs = list(pool.map(predict, [[2, 1, 2], [1, 2]]))
        assert outputs[0][0].tolist() == [4, 2, 4]
        assert outputs[1][1].tolist() == [2, 3]
        assert queue.rows == 2 and queue.reused == 3
        outputs[0][0].numpy()[0] = 100
        assert predict([2])[0].item() == 4
        cancel = Event()
        cancel.set()
        with pytest.raises(TimeoutError):
            predict([3], cancel)
        with pytest.raises(ValueError, match='bad input'):
            predict([-1])
        assert predict([3, 4, 5])[1].tolist() == [4, 5, 6]
        assert len(queue.cache) == 2 and queue.rows == 5
    with pytest.raises(RuntimeError):
        predict([1])


@pytest.mark.parametrize('count', [1, 2, 4])
def test_leaf_jobs(count):
    rust = pytest.importorskip('fastgame.mcts_rust')
    pool = rust.LeafPool(count)
    board = chess.Board()
    keys = [MCTS._position_key(board)]
    for move in ('e4', 'd5', 'e5', 'f5'):
        board.push_san(move)
        keys.append(MCTS._position_key(board))
    keys.append(MCTS._position_key(chess.Board.empty()))
    pool.submit(keys)
    first, second = pool.submit(keys), pool.submit(keys[::-1])
    expected = rust.legal_batch(keys, chess.Move)
    assert second.collect(chess.Move) == expected[::-1]
    assert first.collect(chess.Move) == expected
    with pytest.raises(RuntimeError):
        first.collect(chess.Move)


def test_parallel_ponder(monkeypatch):
    from core.chess_ai import ChessAI
    from integrations.lichess.lichess_bot import Runner, Ponder
    monkeypatch.setenv('CHESS_INFERENCE_DEVICE', 'cpu')
    bot = ChessAI(default_strategy='mcts', shared_inference=True)
    bot.opening_config = ('off', 8)
    bot.mcts.ponder_workers = 2
    task = Ponder(Runner(Mock(), bot, 'test', strategy='mcts'), chess.Board(), 5, 2, 16)
    task.run()
    assert len(task.results) >= 2
    assert len({id(r[2].mcts._cache) for _, r in task.results.values()}) == len(task.results)
    assert not bot.mcts._cache
    board, result = list(task.results.values())[1]
    assert result[2].mcts.shared_queue is None
    assert task.consume(chess.Board(board.fen()), 2, 16) is None
    assert task.consume(board.copy(), 2, 16) in board.legal_moves


def test_shared_games_reproducible(monkeypatch):
    from training.mirror_match import trainer

    class Tiny(torch.nn.Module):
        def forward(self, x):
            return x.new_zeros(len(x), trainer.N_MOVES), x.new_zeros(len(x), 1)

    monkeypatch.setattr(trainer, 'freeze_for_inference', lambda model: model.eval())

    def run(workers):
        games = trainer.shared_games(Tiny(), [(0, 3), (0, 4)], (8, 0, 3, 3, False), workers, 'cpu')
        return [[(x.tobytes(), idx.tolist(), p.tolist(), z) for x, idx, p, z in samples]
                for samples, _ in games]

    games = run(2)
    assert len(games) == 2 and all(len(g) == 3 for g in games)
    assert games == run(1)
