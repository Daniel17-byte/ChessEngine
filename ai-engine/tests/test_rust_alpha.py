"""Parity of the recursive Rust driver with Python and the same callbacks."""
import threading

import chess
import pytest

from search.alpha_beta import Search
from evaluation.benchmarks.rust_alpha import run

rust = pytest.importorskip('fastgame.mcts_rust')
pytestmark = pytest.mark.skipif(not hasattr(rust, 'alpha_beta'), reason='Rebuild Rust alpha-beta')


@pytest.mark.parametrize('fen', [
    chess.STARTING_FEN,
    'r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1',
    '4k3/P7/8/3pP3/8/8/8/4K3 w - d6 0 1',
    '7k/8/5KQ1/8/8/8/8/8 w - - 99 80',
    '7k/8/8/8/8/8/8/K6R b - - 0 1',
])
def test_alpha_iterations(fen):
    board = chess.Board(fen)
    assert run(board, 5, 4, True)[1:] == run(board, 5, 4, False)[1:]
    assert not board.move_stack


def test_native_restores_stack_on_callback_error_and_cancellation():
    board = chess.Board()
    board.push_san('e4')
    event = threading.Event()
    def fail(b):
        raise RuntimeError('test error')
    s = Search(board, lambda b, _: list(b.legal_moves)[:3], fail)
    s.native = True
    s.cancel_event = event
    before = board.fen(), board.move_stack.copy()
    with pytest.raises(RuntimeError, match='test error'):
        s.run(3)
    assert (board.fen(), board.move_stack) == before

    def cancel(b, ply):
        event.set()
        return list(b.legal_moves)
    s.candidates = cancel
    s.order_cache.clear()
    with pytest.raises(TimeoutError):
        s.run(3)
    assert (board.fen(), board.move_stack) == before


def test_review_child_repetition_uses_history_before_root():
    board = chess.Board()
    for uci in 'g1f3 g8f6 f3g1 f6g8 g1f3 g8f6'.split():
        board.push_uci(uci)
    s = Search(board, lambda b, _: [b.parse_uci('f6g8')], lambda b: .75)
    s.native = True
    board.push_uci('f3g1')
    assert s.run(1) == (0., chess.Move.from_uci('f6g8'))
    assert s.last_native and len(board.move_stack) == 7


def test_native_skips_chess960():
    board = chess.Board.from_chess960_pos(478)
    search = Search(board, lambda b, _: list(b.legal_moves)[:2], lambda b: .5)
    assert search.run(1)[0] == .5
    assert not search.last_native


def test_mcts_review_rejects_mating_reply_in_both_backends(monkeypatch):
    from unittest.mock import Mock
    from search.mcts import MCTS
    from search.mcts_defense import review

    board = chess.Board('r4r1k/1ppq2p1/1pnp1nQp/4pN2/4P3/3PB2P/PPP2RP1/R5K1 b - - 11 18')
    moves = [board.parse_uci(m) for m in ('c6e7', 'h8g8')]
    results = []
    for mode in ('0', '1'):
        monkeypatch.setenv('CHESS_RUST_ALPHA', mode)
        engine = MCTS(Mock(), 'cpu', {}, [], None)

        def predict(items):
            for position, key in items:
                engine._store(key, ({m: .01 for m in position.legal_moves}, 0.))

        engine._evaluate_batch = predict
        stats = {}
        choice = review(engine, board, moves, float('inf'), stats)
        assert choice == moves[1] and not board.move_stack
        results.append((stats['depth'], stats['scores']))
    assert results[0] == results[1]


def test_native_ordering_and_null_guards(monkeypatch):
    if not hasattr(rust, "move_guard"):
        pytest.skip("Rebuild native ordering")
    def unexpected(*args):
        pytest.fail("native search called portable ordering")
    for line, allowed in [('e4', True), ('e4 a6 e5 d5', False), ('Nf3 Nf6 Ng1 Ng8', False)]:
        board = chess.Board()
        search = Search(board, lambda b, _: list(b.legal_moves)[:3], lambda b: 0.)
        search.native = search.null_move = True
        for san in line.split():
            board.push_san(san)
        for method in ('_rank', '_cutoff', '_ordered_candidates', 'null_safe'):
            monkeypatch.setattr(search, method, unexpected)
        search.run(4, 0., .1, pv=False)
        assert search.last_native
        assert bool(search.stats['null_probes']) == allowed


@pytest.mark.skipif(not hasattr(rust, 'AlphaTable'), reason='Rebuild native alpha table')
def test_native_table_isolates_reversible_paths_and_search_modes():
    b = chess.Board()
    calls = []
    def evaluate(board):
        calls.append(tuple(board.move_stack))
        return len(calls) / 10

    s = Search(b, lambda *_: [], evaluate)
    s.native = True
    for index, line in enumerate(('Nf3 Nf6 Nc3 Nc6', 'Nc3 Nc6 Nf3 Nf6')):
        b.reset()
        for san in line.split():
            b.push_san(san)
        expected = ((index + 1) / 10, None)
        assert s.run(0) == expected
        assert s.run(0) == expected
    assert s.run(0, probe=True) == (.3, None)
    assert s.run(0, extended=True) == (.4, None)
    assert s._native_table.sizes() == (4, 0)
    s.table.clear()
    assert s._native_table.sizes() == (0, 0)
    assert s.run(0) == (.5, None)


@pytest.mark.skipif(not hasattr(rust, 'AlphaTable'), reason='Rebuild native alpha table')
def test_cached_lines_skip_python_board_and_unwind_deferred_moves(monkeypatch):
    b = chess.Board()
    line = ['e2e4', 'e7e5', 'g1f3']
    s = Search(b, lambda board, ply: [board.parse_uci(line[ply])], lambda _: .25)
    s.native = True
    assert s.run(2)[0] == .25
    assert s._native_table.sizes() == (3, 2)
    pushes = []
    push = b.push
    def track(move):
        pushes.append(move.uci())
        push(move)
    monkeypatch.setattr(b, 'push', track)
    assert s.run(2)[0] == .25
    assert not pushes
    def interrupted(board):
        assert [m.uci() for m in board.move_stack] == line
        raise TimeoutError
    s.evaluate = interrupted
    before = s.stats['nodes']
    with pytest.raises(TimeoutError):
        s.run(3)
    assert pushes == line
    assert s.stats['nodes'] == before + 4
    assert not b.move_stack and b.fen() == chess.STARTING_FEN
    s.order_cache.clear()
    assert s._native_table.sizes()[1] == 0


@pytest.mark.skipif(not hasattr(rust, 'AlphaTable'), reason='Rebuild native alpha table')
def test_cached_child_avoids_python_push(monkeypatch):
    b = chess.Board()
    first = chess.Move.from_uci('e2e4')
    s = Search(b, lambda *_: [first], lambda _: .4)
    s.native = True
    b.push(first)
    assert s.run(0) == (.4, None)
    b.pop()

    def unexpected(*args):
        pytest.fail('A cached child should not be replayed on the Python board')

    monkeypatch.setattr(b, 'push', unexpected)
    assert s.run(1) == (.4, first)
    assert s.stats['hits'] == 1
    assert b.fen() == chess.STARTING_FEN
