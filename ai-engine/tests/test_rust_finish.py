"""Cross-check tactical decisions against the portable orchestration."""
import threading
import time

import chess
import pytest

from evaluation.benchmarks.rust_finish import Legacy
from search import attack_patterns, mate_search, repetition, tactical_kernels as kernels

rust = pytest.importorskip('fastgame.mcts_rust')
pytestmark = pytest.mark.skipif(not hasattr(rust, 'queen_choice'), reason='Rebuild Rust tactics')


@pytest.mark.parametrize('fen, candidate, alternative, expected', [
    ('5r1k/6pp/7N/3Q4/8/8/8/K7 w - - 0 1', 'Qg8+', 'Qa2', 'Qg8+'),
    ('8/5ppk/8/8/8/1K6/4q3/8 b - - 0 62', 'Qb2+', 'f6', 'f6'),
    ('8/5pk1/6p1/8/8/K3p3/1R1p2q1/8 b - - 1 59', 'd1=Q', 'd1=Q', 'Qa8+'),
    ('7k/8/8/8/5n2/8/P7/2Q3K1 w - - 0 1', 'a3', 'Qd1', 'Qd1'),
    ('4k3/8/2p5/3p4/8/8/8/3QK3 w - - 0 1', 'Qxd5', 'Qe2', 'Qe2'),
])
def test_final_selection(monkeypatch, fen, candidate, alternative, expected):
    board = chess.Board(fen)
    chosen, safe, want = map(board.parse_san, (candidate, alternative, expected))
    for backend in (Legacy(rust), rust):
        monkeypatch.setattr(kernels, 'backend', backend)
        assert repetition.tactical_choice(board, chosen, lambda: [chosen, safe]) == want
        assert board.fen() == fen and not board.move_stack


def test_proof_deadline_cancel_and_lazy_candidates(monkeypatch):
    monkeypatch.setattr(kernels, 'backend', rust)
    board = chess.Board('5r1k/6pp/7N/3Q4/8/8/8/K7 w - - 0 1')
    move = board.parse_san('Qg8+')
    def unused():
        pytest.fail('A proven mate must not request the policy again')
    assert repetition.queen_guard(board, move, unused, None) == (move, True)
    cancel = threading.Event()
    cancel.set()
    assert not attack_patterns.prove_attack(board, move, 7, time.monotonic()+1, cancel)
    assert not mate_search.forcing_mate(board, 7, time.monotonic()+1, cancel)
    assert not mate_search.forcing_mate(board, 7, 0)
    assert not board.move_stack


@pytest.mark.parametrize('fen', [
    '5r1k/6pp/7N/3Q4/8/8/8/K7 w - - 0 1',
    '6k1/5ppp/8/8/8/3B4/8/6K1 w - - 0 1',
    '7k/8/5KQ1/8/8/8/8/8 w - - 99 80',
    '4k3/P7/8/3pP3/8/8/8/4K3 w - d6 0 1',
    'r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1',
])
def test_checking_lines(monkeypatch, fen):
    for board in (chess.Board(fen), chess.Board(fen).mirror()):
        for depth in (1, 3, 5):
            monkeypatch.setattr(kernels, 'backend', Legacy(rust))
            expected = mate_search.forcing_mate(board, depth, time.monotonic()+2)
            monkeypatch.setattr(kernels, 'backend', rust)
            assert mate_search.forcing_mate(board, depth, time.monotonic()+2) == expected
            assert not board.move_stack
