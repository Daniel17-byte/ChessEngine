"""Parity of the native search driver with the portable control flow."""
import random
import time
from pathlib import Path
from unittest.mock import patch

import chess
import numpy as np
import pytest
import torch

from search.mcts import MCTS
from search.batching import InferenceTuner
from search import tactical_kernels as kernels

rust = pytest.importorskip('fastgame.mcts_rust')
pytestmark = pytest.mark.skipif(not hasattr(rust, 'search_move'), reason='rebuild MCTS extension')


def engine(driver, arena=False):
    from core.chess_ai import inference_policy
    mapping = inference_policy.mapping

    class Net(torch.nn.Module):
        def forward(self, x):
            return torch.arange(len(mapping)).float().expand(len(x), -1) / 512, x[:, :1, 0, 0] * .1

    m = MCTS(Net(), torch.device('cpu'), mapping, list(mapping), None, batch_size=32)
    m.rust = rust
    m.rust_driver = driver
    m.rust_tree = m.rust_rollouts = m.rust_board = m.rust_tt = m.rust_pipeline = m.rust_control = True
    m.arena = arena
    m._cache = m.new_cache()
    m.rng = np.random.default_rng(42)
    m.full_search = True
    return m


@pytest.mark.parametrize('arena', [False, True])
def test_root_driver_and_runner(arena):
    pytest.importorskip('fastgame.board_encode')
    b = chess.Board()
    for san in 'e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3'.split():
        b.push_san(san)
    history = b.move_stack.copy()
    results = []
    for driver in (False, True):
        m = engine(driver, arena)
        m.draw_on_threefold = True
        m.retain_root = True
        m.tree_workers = 2 if arena else 1
        m.set_leaf_workers(2)
        move = m.search(b, 512)
        assert m.last_native_driver == driver
        assert m.last_native_runner == driver
        assert m.last_native_control
        assert move in b.legal_moves and b.move_stack == history
        results.append((move, [(c.move, c.visit_count, c.total_value) for c in m._root.children],
                        m.shortlist(b, 64, 5), m.get_policy_and_value(b, 128)))
    assert results[0] == results[1]


def test_reuse_reply_and_reset_on_wrong_history():
    b = chess.Board()
    m = engine(True)
    m.draw_on_threefold = True
    b.push(m.search(b, 384))
    child = max(m._root.children, key=lambda n: n.visit_count)
    b.push(child.move)
    assert m._acquire_root(b) is child
    assert child.parent is None
    b.push(m.search(b, 64))
    b.push(next(iter(b.legal_moves)))
    assert m._acquire_root(chess.Board(b.fen())).visit_count == 0


def test_tuner_parity():
    rng = random.Random(17)
    ref, native = InferenceTuner(), rust.InferenceTuner()
    for _ in range(300):
        n = rng.randrange(1, 129)
        elapsed = rng.random()
        ref.observe(n, elapsed)
        native.observe(n, elapsed)
        width = rng.choice([8, 32, 63, 64, 128])
        assert ref.limit(width) == native.limit(width)


def test_quick_mate_resets_previous_search():
    m = engine(True)
    m.search(chess.Board(), 32)
    b = chess.Board()
    for san in ('f3', 'e5', 'g4'):
        b.push_san(san)
    assert b.san(m.search(b, 256, mate_depth=3)) == 'Qh4#'
    assert m.last_native_driver and not m.last_native_runner
    assert m.last_simulations == 0 and m._root is None


def test_claimable_draw_conversion_from_cache():
    from evaluation.benchmarks.replay_mistakes import cases
    data = Path(__file__).parents[1] / 'evaluation/benchmarks/mistakes.json'
    _, b, original, target = next(row for row in cases(data) if row[0] == 'B7nGcqys')
    m = engine(True)
    m._store(m._position_key(b), ({}, .8))
    child = b.copy()
    child.push(target)
    m._store(m._position_key(child), ({}, -.8))
    raw = lambda x: (x.from_square, x.to_square, x.promotion)
    result = rust.verify_conversion(kernels.reversible_keys(b), b.halfmove_clock,
                                    raw(original), [raw(original), raw(target)], m._cache.table, 1., None)
    assert result == raw(target)


def test_tactical_votes_match_portable_review():
    from search.mcts_defense import review
    from search import mcts_defense as defense
    from types import SimpleNamespace
    rng = random.Random(124)
    b = chess.Board()
    moves = list(b.legal_moves)[:12]
    for _ in range(60):
        scores = {(i, mv): rng.randint(-10, 10) / 20 for i in range(1, 5) for mv in moves}
        changes = {mv: rng.choice([-100, 0, 100, 300, 500]) for mv in moves}
        attacks = {mv.uci(): rng.randint(0, 4) for mv in moves}
        votes = {mv.uci(): (rng.randint(0, 500), rng.random()) for mv in moves}
        reply = chess.Move.from_uci('g8f6')
        def run(search, depth):
            return scores[depth, search.board.peek()], reply
        results = []
        for native in (False, True):
            stats = dict(root=votes, attacks=attacks, worst={moves[0].uci(): ('g8f6', -.7)})
            backend = rust if native else SimpleNamespace()
            with patch.object(defense.Search, 'run', run), patch.object(kernels, 'backend', backend), \
                    patch.object(defense, 'pawn_options', return_value=(moves, changes)), \
                    patch.object(defense, 'pressure', return_value=0), \
                    patch.object(defense, 'trap_threats', return_value=[]), \
                    patch.object(defense, 'pawn_attacks', return_value=[]):
                choice = review(engine(native), b, moves, time.monotonic() + 2, stats)
                results.append((choice, stats))
        assert results[0] == results[1]
