"""Parity of model candidate selection and MCTS tactical review."""
import time
from unittest.mock import Mock

import chess
import numpy as np
import pytest
import torch

from core.chess_ai import ChessAI, inference_policy, move_list
from search import mcts_defense as defense, tactical_kernels as kernels
from search.mcts import MCTS
from training.common.encoding import encode_board_array

rust = pytest.importorskip('fastgame.mcts_rust')
pytestmark = pytest.mark.skipif(not hasattr(rust, 'scan_attacks'), reason='Rebuild Rust policy')


def engine():
    bot = ChessAI.__new__(ChessAI)
    bot.move_to_idx = dict(zip(move_list, range(len(move_list))))
    bot.mcts = MCTS(Mock(), torch.device('cpu'), inference_policy.mapping, move_list, encode_board_array)
    bot.mcts.extension = inference_policy
    bot.mcts.rust = rust
    bot.mcts.rust_tt = bot.mcts.compact_policy = True
    bot.mcts._cache = bot.mcts.new_cache()
    return bot


@pytest.mark.parametrize('fen', [
    chess.STARTING_FEN, '4r2k/3P2pp/8/8/8/8/5PPP/6K1 w - - 0 1',
    'r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1',
    '7k/8/8/3pP3/4K3/8/8/8 w - d6 0 1',
    '7k/6Q1/6K1/8/8/8/8/8 b - - 0 1',
])
def test_ranking_and_ties(fen):
    bot = engine()
    b = chess.Board(fen)
    for row in (torch.arange(len(move_list)).float(), torch.zeros(len(move_list))):
        for width in (1, 5, 100):
            bot.mcts.compact_policy = False
            expected = bot._top_legal_model_moves(b, row, width)
            bot.mcts.compact_policy = True
            for bot.mcts.zero_copy in (True, False):
                assert bot._top_legal_model_moves(b, row, width) == expected
    assert not b.move_stack


def test_cache_ranking_numpy_and_torch():
    b = chess.Board()
    bot = engine()
    row = torch.arange(len(move_list)).float()
    for data in (row, row.numpy()):
        cache = {}
        legal, top = bot._native_ranking(b, data, 3, cache, kernels.key(b))
        same, all_moves = bot._native_ranking(b, data, 100, cache, kernels.key(b))
        assert same is legal and top == all_moves[:3] and set(all_moves) == set(legal)
    assert bot._native_ranking(b, row.zero_(), 3, {}, kernels.key(b)) is None
    assert bot._native_ranking(b, row.fill_(np.nan), 3, {}, kernels.key(b)) is None


def test_missing_promotions_in_packed_policy():
    bot = engine()
    b = chess.Board('4r2k/3P2pp/8/8/8/8/5PPP/6K1 w - - 0 1')
    key = kernels.key(b)
    row = torch.linspace(-1., 1., len(move_list))
    indices = [inference_policy.mapping[m.uci()] for m in b.legal_moves]
    expected = inference_policy.extend(b, row)[indices].softmax(0).tolist()
    bot.mcts._policy()
    bot.mcts._store_packed([key], None, row[None], [.2])
    probs, value = bot.mcts._cache[key]
    assert list(probs) == list(b.legal_moves)
    assert list(probs.values()) == pytest.approx(expected, abs=1e-6)
    assert value == .2


def test_scan_and_width_against_portable(monkeypatch):
    from evaluation.benchmarks.rust_policy import positions
    monkeypatch.setattr(kernels, 'backend', rust)
    for b in positions(100):
        ranked = list(b.legal_moves)
        old_forks, old_tags, forks, tags = {}, {}, {}, {}
        old = defense._portable_attacks(b, ranked, time.monotonic()+2, old_forks, old_tags)
        new = defense.attacking_moves(b, ranked, time.monotonic()+2, forks, tags)
        assert (list(old.items()), old_forks, old_tags) == (list(new.items()), forks, tags), b.fen()
        targets = rust.passer_targets(kernels.key(b))
        for m in ranked:
            passed = (not m.promotion and b.pawns & chess.BB_SQUARES[m.from_square]
                      and targets & chess.BB_SQUARES[m.to_square])
            assert bool(passed) == defense.advanced_passer(b, m)
        monkeypatch.setattr(kernels, 'backend', None)
        width = defense.adaptive_width(b, tags)
        monkeypatch.setattr(kernels, 'backend', rust)
        assert defense.adaptive_width(b, tags) == width


def test_tactical_pool_and_clock_limits(monkeypatch):
    from evaluation.benchmarks.rust_policy import positions
    from evaluation.benchmarks.rust_policy import PreviousReview
    previous = PreviousReview(rust)
    for i, board in enumerate(positions(100)):
        ranked = list(board.legal_moves)[::-1]
        if i % 2:
            ranked = ranked[:5]
        results = []
        for backend in (previous, rust):
            monkeypatch.setattr(kernels, 'backend', backend)
            stats = {'review_cap': 4 + i % 10}
            chosen = defense.tactical_pool(board, ranked, time.monotonic()+2, stats,
                                           clock_ms=(4999, 5000, 14999, 15000, None)[i % 5],
                                           post_book=bool(i % 3))
            results.append((chosen, stats))
        assert results[0] == results[1], board.fen()
