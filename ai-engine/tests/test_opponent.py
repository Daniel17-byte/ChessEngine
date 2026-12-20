import time
from unittest.mock import Mock, patch

import chess
import pytest

from search.mcts import MCTS
from search.mcts_defense import review
from search.opponent import ReplyCoverage, worst_replies


def test_replies_round_robin_skip_pending_and_reuse():
    board = chess.Board()
    m = MCTS(Mock(), 'cpu', {}, [], None)
    m._store(m._position_key(board), ({board.parse_san("e4"): 1.}, 0.))
    parent = m._acquire_root(board).children[0]
    board.push(parent.move)
    m._expand_from_cached(parent, {x: 0. for x in board.legal_moves})
    coverage = ReplyCoverage(12000)
    coverage.update([parent], 0)
    first, second = parent.children[:2]
    first.visit_count = 3
    second.virtual_loss = 1
    assert coverage.select(parent) is parent.children[2]
    second.virtual_loss = 0
    while (node := coverage.select(parent)) is not None:
        node.visit_count += 1
    assert all(c.visit_count == 3 for c in parent.children)
    assert coverage.remaining == 600 - 58
    first.total_value = 1.5
    second.total_value = 1.9
    second.visit_count = 2
    assert worst_replies([parent], [parent.move])[parent.move.uci()] == (first.move.uci(), -.5)


@pytest.mark.parametrize('stable', [True, False])
def test_worst_case_requires_repeated_confirmation(stable):
    board = chess.Board()
    moves = [board.parse_san(m) for m in ('e4', 'd4')]
    stats = {'root': {'e2e4': (300, .2)}, 'worst': {'e2e4': ('c7c5', -.8)}}
    def run(search, depth):
        if search.board.peek() == moves[0]:
            return 0., chess.Move.from_uci('c7c5' if stable or depth % 2 else 'e7e5')
        return .15, chess.Move.from_uci('d7d5')
    with patch('search.mcts_defense.Search.run', run):
        result = review(Mock(cancel_event=None), board, moves, time.monotonic()+1, stats)
    assert result == moves[int(stable)]
    assert bool(stats['confirmed_replies']) == stable


def test_non_policy_reply_added_from_board():
    b = chess.Board('r1b5/2b1rkpp/pp3p2/8/1N1R4/2P1B3/PP3PPP/4R1K1 b - - 4 21')
    m = b.parse_san('Bb7')
    bot = MCTS(Mock(), 'cpu', {}, [], None)
    b.push(m)
    reply = b.parse_san('Nd5')
    bot._store(bot._position_key(b), ({b.parse_san('a3'): 1.}, 0.))
    b.pop()
    def probe(search, depth):
        assert reply in search.candidates(search.board, 1)
        return 0., reply
    with patch('search.mcts_defense.Search.run', probe):
        review(bot, b, [m], time.monotonic()+1, {})
    assert not b.move_stack


def test_timed_coverage_prioritizes_unseen_forcing_replies():
    board = chess.Board()
    m = MCTS(Mock(), 'cpu', {}, [], None)
    board.push_san("e4")
    move = board.parse_san("d5")
    m._store(m._position_key(board), ({move: 1.}, 0.))
    parent = m._acquire_root(board).children[0]
    child = board.copy()
    child.push(move)
    capture = child.parse_san("exd5")
    m._expand_from_cached(parent, {child.parse_san("a3"): .05, capture: .001})
    coverage = ReplyCoverage(12000, board)
    coverage.update([parent], 0)
    forced = []
    coverage.supplement(forced, 16)
    assert forced == [parent]
    assert coverage.select(parent).move == capture
    assert board.ply() == 1
