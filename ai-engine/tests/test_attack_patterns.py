import time
import chess
import pytest

from search.attack_patterns import patterns, prove_attack, snapshot
from search.mcts_defense import tactical_pool, review


@pytest.mark.parametrize("fen,uci,label", [
    ("4k3/8/8/8/4N3/8/8/4R1K1 w - - 0 1", "e4c5", "discovery"),
    ("4k3/4n3/8/8/8/8/8/R5K1 w - - 0 1", "a1e1", "pin"),
    ("4r3/4k3/8/8/8/8/8/R5K1 w - - 0 1", "a1e1", "skewer"),
    ("6k1/8/4n3/8/3n1n2/8/8/3RR2K w - - 0 1", "e1f1", "overload"),
    ("6k1/8/4n3/8/3q4/8/8/3RR2K w - - 0 1", "e1e6", "remove_guard"),
    ("5r1k/6pp/7N/8/8/8/7K/R7 w - - 0 1", "a1g1", "coordination"),
    ("6k1/5ppp/8/8/8/3B4/8/6K1 w - - 0 1", "d3h7", "king_sacrifice"),
])
def test_pattern(fen, uci, label):
    b = chess.Board(fen)
    assert b.is_valid()
    m = b.parse_uci(uci)
    before = snapshot(b)
    captured = b.piece_type_at(m.to_square)
    b.push(m)
    assert label in patterns(b, m, before, captured)


def test_smothered_mate_sacrifice_and_deadline():
    b = chess.Board("5r1k/6pp/7N/8/8/1Q6/8/6K1 w - - 0 1")
    m = b.parse_san("Qg8+")
    assert not prove_attack(b, m, 5, time.monotonic()-1)
    assert prove_attack(b, m, 5, time.monotonic()+1)
    assert not b.move_stack


def test_unsound_bishop_sacrifice_is_not_forced():
    b = chess.Board("6k1/5ppp/8/8/8/3B4/8/6K1 w - - 0 1")
    assert not prove_attack(b, b.parse_san("Bxh7+"), 9, time.monotonic()+1)


def test_review_prioritizes_verified_queen_sacrifice():
    b = chess.Board("5r1k/6pp/7N/8/8/1Q6/8/6K1 w - - 0 1")
    m = b.parse_san("Qg8+")
    ranked = [x for x in b.legal_moves if x != m] + [m]
    stats = {}
    pool = tactical_pool(b, ranked, time.monotonic()+1, stats)
    assert m in pool
    assert review(None, b, pool, time.monotonic()+1, stats) == m
    assert stats['reason'] == 'forced_mate'
