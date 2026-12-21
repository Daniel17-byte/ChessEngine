import threading
import time

import chess
import pytest

from search import tactical_kernels as kernels
from search.mate_search import forced_mate
from evaluation.benchmarks.rust_tactics import sample

rust = pytest.importorskip('fastgame.mcts_rust')


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.setattr(kernels, 'backend', rust)


@pytest.mark.parametrize('fen', [
    '4k3/P7/8/3pP3/8/8/8/4K3 w - d6 0 1',
    'r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1',
    '5r1k/6pp/7N/8/8/1Q6/8/6K1 w - - 0 1',
    '4k3/8/2p5/3p4/8/8/8/3QK3 w - - 0 1',
    '4k3/4n3/8/8/8/8/8/R5K1 w - - 0 1',
    '4k3/8/8/8/4N3/8/8/4R1K1 w - - 0 1',
    '7k/8/5KQ1/8/8/8/8/8 w - - 99 80',
])
def test_tactical_parity(fen, monkeypatch):
    for board in (chess.Board(fen), chess.Board(fen).mirror()):
        moves = list(board.legal_moves)
        def run():
            return (kernels.ordered(board, moves),
                    [kernels.see(board, m) for m in moves],
                    kernels.quiet(board), kernels.quiet(board, 3, -120, 120),
                    forced_mate(board, 3), sample(board, moves))
        before = board.fen()
        native = run()
        with monkeypatch.context() as patch:
            patch.setattr(kernels, 'backend', None)
            assert run() == native
        assert board.fen() == before and not board.move_stack


def test_repetition_and_automatic_clock():
    board = chess.Board()
    for uci in 'g1f3 g8f6 f3g1 f6g8'.split() * 2:
        board.push_uci(uci)
    assert kernels.quiet(board, 2, 100, 200) == 0
    assert len(board.move_stack) == 8
    assert kernels.quiet(chess.Board('7k/8/5KQ1/8/8/8/8/8 w - - 100 80')) == 0
    assert kernels.quiet(chess.Board('7k/6Q1/5K2/8/8/8/8/8 b - - 100 80')) == -30000


def test_budget_and_cancel_leave_no_partial_proof():
    board = chess.Board()
    cancel = threading.Event()
    cancel.set()
    stats = {}
    assert forced_mate(board, 9, cancel=cancel, stats=stats) is None
    assert stats['completed'] == 1
    with pytest.raises(TimeoutError):
        rust.mate_iteration([kernels.key(board)], 0, 7, 1., cancel)
    with pytest.raises(TimeoutError):
        rust.quiescence([kernels.key(board)], 0, 4, -30000, 30000, 0.)
    assert forced_mate(board, 9, deadline=time.monotonic() + .01, stats=stats) is None
    assert 1 <= stats['completed'] < 9
    assert not board.move_stack


def test_chess960_fallback():
    board = chess.Board.from_chess960_pos(478)
    assert not kernels.standard(board)
    assert kernels.quiet(board) == kernels.reference.quiet(board)
