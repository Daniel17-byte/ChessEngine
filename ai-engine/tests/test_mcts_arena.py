"""Regression cases for native selection, buffering and incremental features."""
import random

import chess
import numpy as np
import pytest
import torch

from search.mcts import MCTS

rust = pytest.importorskip("fastgame.mcts_rust")
pytestmark = pytest.mark.skipif(not hasattr(rust, "ArenaNode"), reason="Rebuild Rust MCTS")


def test_delta_features_exact_including_special_moves():
    rng = random.Random(490)
    boards = []
    for fen, moves in [
        ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", "e1g1 e8c8"),
        ("7k/8/8/3pP3/4K3/8/8/8 w - d6 0 1", "e5d6"),
        ("4k3/P7/8/8/8/8/7p/4K3 w - - 0 1", "a7a8n h2h1q"),
    ]:
        b = chess.Board(fen)
        boards.append(b.copy())
        for move in moves.split():
            b.push_uci(move)
            boards.append(b.copy())
    for _ in range(10):
        b = chess.Board()
        for _ in range(100):
            if b.is_game_over():
                break
            boards.append(b.copy(stack=False))
            b.push(rng.choice(list(b.legal_moves)))
    keys = [MCTS._position_key(b) for b in boards]
    assert rust.encode_delta(keys) == rust.encode_batch(keys)
    with pytest.raises(ValueError):
        rust.encode_delta([(*keys[0][:-1], 64)])


def test_buffer_matches_bytes_and_rejects_strides():
    if not rust.BUFFER:
        pytest.skip("Optional Python 3.11+ buffer protocol")
    view = np.array([[.4, .8], [np.nan, 2.]], np.float32)
    policy = rust.Policy([((6, 21, None), 0), ((6, 23, None), 1)])
    keys = [MCTS._position_key(chess.Board()), MCTS._position_key(chess.Board().mirror())]
    cache = rust.Predictions(2)
    for data in (view.tobytes(), view):
        policy.store(cache, keys, data, [.1, .2], None)
        result = [cache.get(k).unpack(chess.Move) for k in keys]
        if isinstance(data, bytes):
            expected = result
        else:
            assert result == expected
    with pytest.raises(ValueError):
        policy.store(cache, keys, view[:, ::-1], [.1, .2], None)


def test_arena_detach_and_identity():
    root = rust.ArenaNode()
    b = chess.Board()
    root.expand(dict.fromkeys(b.legal_moves, .05))
    first = root.children[0]
    assert first == root.best_child() and first in set(root.children)
    b.push(first.move)
    first.expand(dict.fromkeys(b.legal_moves, .05))
    grandchild = first.children[0]
    grandchild.backup(.25)
    detached = first.detached()
    assert detached.parent is None and detached != first
    assert detached.arena_size == 21 and root.arena_size == 41
    assert detached.children[0].parent == detached
    detached.children[0].backup(.5)
    assert root.visit_count == 1 and detached.visit_count == 2
    assert detached.best_move_by_visits() == grandchild.move


@pytest.mark.parametrize('workers', [1, 2, 4])
def test_arena_search_and_cancellation(workers):
    pytest.importorskip('fastgame.board_encode')
    class Fixed(torch.nn.Module):
        def forward(self, x):
            return torch.zeros(len(x), 1), torch.full((len(x), 1), .2)

    m = MCTS(Fixed(), torch.device('cpu'), {}, [], None, batch_size=32)
    m.rust = rust
    m.rust_tree = m.rust_rollouts = m.rust_board = m.rust_pipeline = m.rust_tt = True
    m._cache = m.new_cache()
    m.tree_workers = workers
    b = chess.Board()
    results = []
    for m.arena in (False, True):
        m.reset_tree()
        m.clear_cache()
        root = m._acquire_root(b)
        assert m._run_simulations(root, b, 256, competitive=True) == 256
        assert sum(c.visit_count for c in root.children) == 256
        assert not root.virtual_loss and all(not n.virtual_loss for n in root.children)
        results.append([(c.move, c.visit_count, c.total_value) for c in root.children])
    if workers == 1:
        assert results[0] == results[1]
    m.advance(root.best_move_by_visits())
    assert m._root.parent is None and m._root.arena_size <= root.arena_size
    m.clear_cache()
    def fail(_):
        raise TimeoutError()
    m.model = fail
    with pytest.raises(TimeoutError):
        m._run_simulations(root, b, 64)
    assert not root.virtual_loss and all(not n.virtual_loss for n in root.children)
