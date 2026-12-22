from types import SimpleNamespace
from unittest.mock import patch
import threading
import time

import chess
import pytest

from evaluation.benchmarks.mcts_conflicts import positions
from search import tactical_kernels as kernels
from search.mcts_conflict import resolve_conflict
from search.opening_book import book_move
from search.repetition import tactical_choice

rust = kernels.backend
native = pytest.mark.skipif(not hasattr(rust, 'conflict_vote'), reason='rebuild MCTS extension')


def position(game, number):
    return next((b, old, target) for gid, b, old, target in positions(0)
                if gid == game and b.fullmove_number == number)


def raw(move):
    return move.from_square, move.to_square, move.promotion


def test_replay_history():
    rows = list(positions(0))
    assert len(rows) == 7
    for _, b, old, target in rows:
        assert b.move_stack and old in b.legal_moves and target in b.legal_moves and old != target


@native
def test_sacrifice_survives_material_alarm():
    b, _, sacrifice = position('YPD0nk41', 31)
    assert tactical_choice(b, sacrifice, lambda: [b.parse_san('Bc6')]) == sacrifice


@native
@pytest.mark.parametrize('gid,number,wrong,threshold', [
    ('U20T0pt7', 35, 'Rf1', 150),
    ('YPD0nk41', 31, 'Bc6', 500),
    ('va0ziq4l', 42, 'Kxe5', 300),
    ('6XieKXQJ', 39, 'Rd7+', 300),
])
def test_forcing_compare(gid, number, wrong, threshold):
    b, _, target = position(gid, number)
    moves = [raw(b.parse_san(wrong)), raw(target)]
    before = b.fen(), b.move_stack.copy()
    depth, scores, nodes = rust.conflict_scores(kernels.reversible_keys(b), b.halfmove_clock, moves, 2., None)
    assert depth == 8 and nodes > 0 and scores[1] - scores[0] >= threshold
    assert (b.fen(), b.move_stack) == before


@native
def test_budget_and_cancel():
    b, old, target = position('U20T0pt7', 35)
    args = kernels.reversible_keys(b), b.halfmove_clock, [raw(old), raw(target)]
    assert rust.conflict_scores(*args, 1e-10, None) is None
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(TimeoutError):
        rust.conflict_scores(*args, 1., cancel)
    assert rust.conflict_scores(args[0], 100, args[2], 1., None) is None


@native
def test_conflicting_votes_logged_and_protected():
    b, old, target = position('U20T0pt7', 35)
    engine = SimpleNamespace(last_review={}, last_simulations=512)
    root = SimpleNamespace(children=[SimpleNamespace(move=old, visit_count=400),
                                     SimpleNamespace(move=target, visit_count=20)])
    def resolve(move, deadline):
        return resolve_conflict(engine, b, root, old, target, old, old, old, move, deadline)
    assert resolve(old, time.monotonic() - 1) == old
    assert resolve(old, time.monotonic() + 1) == target
    assert engine.last_review['overrides'] == [('conflict', old.uci(), target.uci())]
    assert resolve(target, time.monotonic() + 1) == target
    assert engine.last_review['conflict'] == 'protected'


@native
def test_override_needs_evidence():
    assert rust.conflict_vote([0, 0], 8, [40, 800], 1, 1, False, True)[0] == 1
    assert rust.conflict_vote([30000, 0], 8, [40, 800], 1, 1, False, True)[0] == 0
    assert rust.conflict_vote([0, 300], 4, [800, 40], 0, 1, True, True)[0] == 0


def test_auto_sicilian_diversity_keeps_explicit_line():
    board = chess.Board()
    for san in ('e4', 'c5', 'Nf3'):
        board.push_san(san)
    with patch('search.opening_book.reader', return_value=None), patch('search.opening_book.random.choices') as pick:
        pick.return_value = [board.parse_san('e6')]
        assert book_move(board, ('auto', 8)) == board.parse_san('e6')
        assert {board.san(m) for m in pick.call_args.args[0]} == {'e6', 'd6', 'Nc6'}
        assert book_move(board, ('sicilian', 8)) == board.parse_san('d6')
