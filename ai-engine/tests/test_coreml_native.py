"""Portable dispatch checks and opt-in comparison against the local CoreML export."""
import os
import sys
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from models import accelerated
from search import native_search


def test_native_heads(monkeypatch, tmp_path):
    class Session:
        def __init__(self, path, width):
            assert path.endswith('network.mlpackage')
            assert width == 3

        def predict(self, arr):
            assert arr.flags.c_contiguous and arr.dtype == np.float32
            return bytearray(arr[:, :3, 0, 0].tobytes()), bytearray(arr[:, 3, 0, 0].tobytes())

    monkeypatch.setenv('CHESS_RUST_COREML', '1')
    monkeypatch.setattr(native_search, 'rust', SimpleNamespace(CoreML=Session))
    runtime = accelerated.Runtime('coreml', tmp_path, 3)
    x = torch.arange(129 * 1152).reshape(129, 18, 8, 8).transpose(2, 3)
    policy, value = runtime(x)
    torch.testing.assert_close(policy, x[:, :3, 0, 0].float())
    torch.testing.assert_close(value, x[:, 3:4, 0, 0].float())


@pytest.mark.parametrize('mode', ['disabled', 'old', 'failed'])
def test_coreml_fallback(monkeypatch, tmp_path, mode):
    def load(*args):
        assert mode == 'failed'
        raise RuntimeError('unavailable')

    monkeypatch.setenv('CHESS_RUST_COREML', '0' if mode == 'disabled' else '1')
    monkeypatch.setattr(native_search, 'rust', None if mode == 'old' else SimpleNamespace(CoreML=load))
    marker = object()
    monkeypatch.setitem(sys.modules, 'coremltools', SimpleNamespace(
        ComputeUnit=SimpleNamespace(ALL=1), models=SimpleNamespace(MLModel=lambda *a, **k: marker)))
    assert accelerated.Runtime('coreml', tmp_path, 3).session is marker


@pytest.mark.skipif(not os.getenv('CHESS_TEST_COREML'), reason='requires a local Miguel V2 export and CoreML')
def test_miguel_coreml_parity(monkeypatch):
    path = accelerated.paths.ROOT / 'models/production/miguelV2_best.pth'
    monkeypatch.setenv('CHESS_RUST_COREML', '1')
    native = accelerated.Runtime('coreml', path, 1964)
    assert native.native is not None
    monkeypatch.setenv('CHESS_RUST_COREML', '0')
    reference = accelerated.Runtime('coreml', path, 1964)
    with pytest.raises(ValueError):
        native.native.predict(np.zeros((1, 17, 8, 8), np.float32))
    generator = torch.Generator().manual_seed(12)
    for n in (1, 8, 32, 128, 129, 128, 128, 1):
        x = torch.randint(2, (n, 18, 8, 8), generator=generator).float()
        torch.testing.assert_close(native(x), reference(x))


@pytest.mark.skipif(not os.getenv('CHESS_TEST_COREML'), reason='requires a local Miguel V2 export and CoreML')
def test_mcts_direct_coreml(monkeypatch):
    import chess
    from core.chess_ai import inference_policy
    from search.mcts import MCTS

    monkeypatch.setenv('CHESS_RUST_COREML', '1')
    path = accelerated.paths.ROOT / 'models/production/miguelV2_best.pth'
    net = accelerated.Runtime('coreml', path, 1964).eval()
    mapping = inference_policy.mapping
    engine = MCTS(net, torch.device('cpu'), mapping, list(mapping), None, batch_size=32)
    engine.set_leaf_workers(2)
    engine.full_search = True
    board = chess.Board()
    for move in 'e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3'.split():
        board.push_san(move)
    calls = []
    predict = engine._predict_planes

    def counted(planes, count):
        calls.append(count)
        return predict(planes, count)

    monkeypatch.setattr(engine, '_predict_planes', counted)
    for delta in (False, True):
        engine.incremental = delta
        results = []
        for direct in (False, True):
            calls.clear()
            engine.direct_coreml = direct
            engine.reset_tree()
            engine.clear_cache()
            root = engine._acquire_root(board)
            assert engine._run_simulations(root, board, 256, competitive=True) == 256
            assert bool(calls) == (not direct)
            results.append([(c.move, c.visit_count, c.total_value) for c in root.children])
        assert results[0] == results[1]

    # Exercise multiple chunks with a partial tail and changing batch sizes.
    for delta in (False, True):
        engine.incremental = delta
        engine.batch_size = 256
        results = []
        for chunk in (0, 128):
            engine.coreml_chunk = chunk
            engine.reset_tree()
            engine.clear_cache()
            root = engine._acquire_root(board)
            assert engine._run_simulations(root, board, 1024, competitive=True) == 1024
            assert bool(engine.last_coreml_overlaps) == bool(chunk)
            results.append([(c.move, c.visit_count, c.total_value) for c in root.children])
        assert results[0] == results[1]

    # A model hook must still see inference even when the direct path is enabled.
    with net.register_forward_hook(lambda *_: None):
        engine.reset_tree()
        engine.clear_cache()
        root = engine._acquire_root(board)
        engine._run_simulations(root, board, 32)
        assert calls


@pytest.mark.skipif(not os.getenv('CHESS_TEST_COREML'), reason='requires a local Miguel V2 export and CoreML')
def test_private_review_net(monkeypatch):
    import chess
    from core.chess_ai import inference_policy
    from search.mcts import MCTS, encode_board_array

    monkeypatch.setenv('CHESS_RUST_COREML', '1')
    path = accelerated.paths.ROOT / 'models/production/miguelV2_best.pth'
    net = accelerated.Runtime('coreml', path, 1964).eval()
    mapping = inference_policy.mapping
    engine = MCTS(net, torch.device('cpu'), mapping, list(mapping), encode_board_array, batch_size=32)
    engine.extension = inference_policy
    board = chess.Board()
    base = engine._cache
    root_key = engine._position_key(board)
    engine._store(root_key, ({}, .25))
    engine._review_base = base
    engine._cache = engine.new_cache()
    reviewer = engine._review_net(board)
    assert reviewer.prediction(root_key, chess.Move, True) == .25 and reviewer.calls == 0
    for move in ('e4', 'c5', 'Nf3', 'Nc6'):
        board.push_san(move)
        key = engine._position_key(board)
        value = reviewer.prediction(key, chess.Move, True)
        policy, score = reviewer.prediction(key, chess.Move, False)
        assert score == value and set(policy) == set(board.legal_moves)
        assert key not in base
        engine._evaluate_batch([(board, key)])
        expected, expected_score = engine._cache[key]
        assert expected_score == score
        assert policy == pytest.approx(expected, abs=1e-6)
    assert reviewer.calls == 4 and len(base) == 1
