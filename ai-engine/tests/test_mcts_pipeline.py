import chess
import numpy as np
import pytest
import torch

from search.batching import InferenceTuner
from search.mcts import MCTS


def test_tuning_requires_samples_respects_caps_and_retries():
    tuner = InferenceTuner()
    for _ in range(2):
        tuner.observe(64, .004)
        tuner.observe(128, .02)
    assert tuner.limit(128) == 128
    tuner.observe(64, .004)
    tuner.observe(128, .02)
    assert tuner.limit(128) == 64
    assert tuner.limit(16) == 16
    assert 128 in [tuner.limit(128) for _ in range(12)]


def engine():
    rust = pytest.importorskip('fastgame.mcts_rust')
    if not hasattr(rust, 'Policy'):
        pytest.skip('Rebuild the MCTS extension')
    from core.chess_ai import inference_policy
    mapping = inference_policy.mapping

    class Net(torch.nn.Module):
        def forward(self, x):
            return torch.arange(len(mapping)).float().expand(len(x), -1) / 512, x[:, :1, 0, 0]

    m = MCTS(Net(), torch.device('cpu'), mapping, list(mapping), None, batch_size=32)
    m.rust = rust
    m.rust_tree = m.rust_rollouts = m.rust_board = m.rust_tt = m.rust_pipeline = True
    m.compact_policy = True
    m._cache = m.new_cache()
    return m


def test_packed_softmax_order_and_buffers():
    m = engine()
    boards = [chess.Board(fen) for fen in (
        chess.STARTING_FEN,
        '4k3/P7/8/8/8/8/7p/4K3 w - - 0 1',
        'r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1',
        '7k/8/8/3pP3/4K3/8/8/8 w - d6 0 1',
        '7k/6Q1/6K1/8/8/8/8/8 b - - 0 1',
    )]
    keys = [m._position_key(b) for b in boards]
    items = [(None, k) for k in keys]
    m.compact_policy = False
    m._evaluate_native(items)
    reference = m._cache.copy()
    m.compact_policy = True
    for workers in (1, 2):
        m.set_leaf_workers(workers)
        m.clear_cache()
        m._evaluate_native(items * 4)
        for k in keys:
            probs, v = m._cache[k]
            assert list(probs) == list(reference[k][0])
            assert probs == pytest.approx(reference[k][0], abs=1e-6)
            assert v == reference[k][1]
        m.clear_cache()
        m._buffered_native(keys)
        assert set(m._cache) == set(keys)
        for k in keys:
            assert m._cache[k][0] == pytest.approx(reference[k][0], abs=1e-6)


def test_packed_nonfinite_and_missing():
    m = engine()
    b = chess.Board()
    key = m._position_key(b)
    index = m.rust.Policy([((6, 21, None), 0)])
    for val in (np.nan, np.inf, -np.inf, 1000.):
        index.store(m._cache.table, [key], np.array([val], np.float32).tobytes(), [.25], None)
        probs, value = m._cache[key]
        assert value == .25 and sum(probs.values()) == pytest.approx(1)
        assert probs[chess.Move.from_uci('g1f3')] == (1 if np.isfinite(val) else .05)


@pytest.mark.parametrize('workers', [2, 4])
def test_parallel_reservations_release_and_retry(workers):
    pytest.importorskip('fastgame.board_encode')
    m = engine()
    m.tree_workers = workers
    b = chess.Board()
    root = m._acquire_root(b)
    model = m.model
    def fail(_):
        raise TimeoutError
    m.model = fail
    with pytest.raises(TimeoutError):
        m._run_simulations(root, b, 64)
    assert not root.visit_count and not root.virtual_loss
    assert all(not c.virtual_loss for c in root.children)
    m.model = model
    assert m._run_simulations(root, b, 512, competitive=True) == 512
    assert root.visit_count == sum(c.visit_count for c in root.children) == 512
    assert root.best_move_by_visits() in b.legal_moves
    assert not b.move_stack and not root.virtual_loss


def test_parallel_repetition_before_cache():
    pytest.importorskip('fastgame.board_encode')
    m = engine()
    m.tree_workers = 2
    m.draw_on_threefold = True
    b = chess.Board()
    key = m._position_key(b)
    for uci in ('g1f3', 'g8f6', 'f3g1', 'f6g8', 'g1f3', 'g8f6', 'f3g1'):
        b.push_uci(uci)
    m._store(key, ({}, .9))
    m._store(m._position_key(b), ({b.parse_uci('f6g8'): 1.}, 0.))
    root = m._acquire_root(b)
    assert m._run_simulations(root, b, 32) == 32
    assert root.total_value == 0 and not root.virtual_loss


@pytest.mark.parametrize('fen,arena,workers', [
    (chess.STARTING_FEN, False, 1),
    (chess.STARTING_FEN, True, 2),
    # Eight pieces. Capturing the knight requires a board for the seven-piece path.
    ('4k3/pp6/8/8/3n4/8/PP6/3RK3 w - - 0 1', False, 1),
])
def test_direct_batch_statistics(fen, arena, workers, monkeypatch):
    pytest.importorskip('fastgame.board_encode')
    m = engine()
    if not hasattr(m.rust.Rollouts, 'direct_batches'):
        pytest.skip('Rebuild native rollout batches')
    m.arena = m.incremental = arena
    m.full_search = True
    m.tree_workers = workers
    m.set_leaf_workers(2)
    board = chess.Board(fen)
    calls = []
    predict = m._predict_planes

    def counted(planes, count):
        calls.append(count)
        return predict(planes, count)

    monkeypatch.setattr(m, '_predict_planes', counted)
    results = []
    for direct in (False, True):
        m.direct_batches = direct
        m.reset_tree()
        m.clear_cache()
        root = m._acquire_root(board)
        assert m._run_simulations(root, board, 512, competitive=True) == 512
        if fen == chess.STARTING_FEN:
            assert bool(calls) == direct
        results.append([(c.move, c.visit_count, c.total_value) for c in root.children])
    assert results[0] == results[1]
