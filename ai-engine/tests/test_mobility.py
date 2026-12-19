import time
from unittest.mock import Mock, patch

import chess
import pytest

from search.mobility import defenses, pawn_attacks, safe_exits, trapped, trap_threats
from search.mcts_defense import review

FEN = '4k3/1p3ppb/p2q1n1p/P1pP4/2B4N/1PQ2P1P/6P1/6K1 w - - 1 28'


@pytest.mark.parametrize('mirror', [False, True])
def test_escape_by_vacating_square(mirror):
    b = chess.Board(FEN)
    if mirror:
        b = b.mirror()
    original = b.fen()
    threats = trap_threats(b)
    push, knight = threats[0]
    assert knight == (chess.H5 if mirror else chess.H4)
    rescue = b.parse_uci('g7g5' if mirror else 'g2g4')
    assert rescue in list(defenses(b, threats))
    assert b.fen() == original
    b.push(rescue)
    assert push in pawn_attacks(b)
    b.push(push)
    assert safe_exits(b, knight)
    assert not trapped(b)


def test_removable_pawn_is_not_a_trap():
    b = chess.Board(FEN)
    b.push_san('Kf2')
    b.push_san('g5')
    assert trapped(b) == [chess.H4]
    b.set_piece_at(chess.F4, chess.Piece(chess.PAWN, chess.WHITE))
    assert not trapped(b)


def test_recover_escape_outside_policy():
    b = chess.Board(FEN)
    moves = [b.parse_san(m) for m in ('Kf2','Qd2','Kh1')]
    engine = Mock(cancel_event=None)
    stats = {}
    with patch('search.mcts_defense.Search.run', return_value=(0., None)):
        assert review(engine, b, moves, time.monotonic()+1, stats) == b.parse_san('g4')
    assert stats['trap_threats'] == ['g7g5']
    assert b.fen() == FEN
