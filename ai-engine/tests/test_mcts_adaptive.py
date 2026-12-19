from unittest.mock import Mock
import time

import chess
import pytest

from search.mcts import MCTS


def engine():
    board = chess.Board()
    m = MCTS(Mock(), 'cpu', {}, [], None, batch_size=16)
    m.draw_on_threefold = True
    m._store(m._position_key(board), ({board.parse_san('e4'): 1.}, 0.))
    return m, board, m._acquire_root(board)


def test_failed_inference_releases_virtual_visits():
    m, board, root = engine()
    m._evaluate_batch = Mock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        m._run_simulations(root, board, 16)
    assert root.virtual_loss == root.children[0].virtual_loss == 0
    assert not board.move_stack and not root.visit_count


def test_forced_line_expands_beyond_one_leaf():
    m, board, root = engine()
    def evaluate(items):
        for position, key in items:
            m._store(key, ({next(iter(position.legal_moves)): 1.}, 0.))
    m._evaluate_batch = evaluate
    assert m._run_simulations(root, board, 4) == 4
    assert root.children[0].children[0].visit_count == 3


@pytest.mark.parametrize('counts,locked', [((80, 1), True), ((40, 40), False)])
def test_clocked_root_exploration(counts, locked):
    m, board, _ = engine()
    m.reset_tree()
    m._store(m._position_key(board), ({board.parse_san(s): .5 for s in ('e4', 'd4')}, 0.))
    root = m._acquire_root(board)
    root.visit_count = sum(counts)
    for child, count in zip(root.children, counts):
        child.visit_count = count
        child.is_expanded = True
        b = board.copy()
        b.push(child.move)
        m._store(m._position_key(b), ({}, 0.))
    done = m._run_simulations(root, board, 64, time.monotonic()+5, competitive=True)
    assert m.last_locked == locked
    assert done == (32 if locked else 64)
    assert m.last_puct == pytest.approx(.75 if locked else .75 * 1.15)
    assert m.c_puct == .75 and m.last_reused == sum(counts)
    if locked:
        m.full_search = True
        m.last_locked = False
        assert m._run_simulations(root, board, 64, time.monotonic()+5, competitive=True) == 64
        assert not m.last_locked
        assert m._run_simulations(root, board, 64, time.monotonic()-1, competitive=True) == 0
