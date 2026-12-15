from unittest.mock import Mock
import chess
import pytest
from fastgame.tactics import see, quiet, balance, ordered
from search.repetition import tactical_choice
from search.mate_search import forced_mate
from search.mcts import MCTS
from search.endgames import table_move, tables


def test_exchange_and_quiescence():
    b = chess.Board('4k3/8/2p5/3p4/8/8/8/3QK3 w - - 0 1')
    bad = chess.Move.from_uci('d1d5')
    safe = chess.Move.from_uci('d1e2')
    assert see(b, bad) == -800
    assert ordered(b, [bad, safe]) == [safe, bad]
    assert tactical_choice(b, bad, lambda: [safe]) == safe
    b.push(bad)
    assert quiet(b) > balance(b)
    assert b.peek() == bad


def test_special_moves_and_deadline():
    b = chess.Board('4k3/P7/8/3pP3/8/8/8/4K3 w - d6 0 1')
    assert see(b, b.parse_uci('e5d6')) == 100
    assert see(b, b.parse_uci('a7a8q')) == 800
    with pytest.raises(TimeoutError):
        quiet(b, deadline=0)
    assert not b.move_stack


def test_mate_two_defense():
    b = chess.Board('4r3/1k6/pp3r2/1b2P2p/3R1p2/P1R2P2/1P4PP/6K1 w - - 0 35')
    bad, safe = b.parse_uci('e5f6'), b.parse_uci('d4d8')
    b.push(bad)
    assert forced_mate(b, 3)[1] == 2
    b.pop()
    assert tactical_choice(b, bad, lambda: [safe]) == safe
    assert not b.move_stack


def test_tablebase_preserves_win():
    if tables() is None:
        pytest.skip('no local Syzygy')
    b = chess.Board('7k/8/5K2/8/8/8/Q7/8 w - - 0 1')
    b.push(table_move(b))
    assert tables().probe_wdl(b) == -2
    assert table_move(chess.Board()) is None


def test_reuse_only_after_matching_opponent_reply():
    b = chess.Board()
    m = MCTS(Mock(), 'cpu', {}, [], None)
    m.draw_on_threefold = True
    for uci in ('e2e4', 'e7e5', 'g1f3'):
        move = b.parse_uci(uci)
        m._store(m._position_key(b), ({move: 1.0}, 0.1))
        b.push(move)
    b.reset()
    b.push(m.search(b, simulations=2))
    subtree = m._root.children[0]
    b.push_uci('e7e5')
    assert m._acquire_root(b) is subtree
    assert subtree.parent is None and subtree.visit_count > 0
