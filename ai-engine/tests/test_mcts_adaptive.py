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


def test_q_candidate_requires_support_and_margin():
    from search.mcts import q_challenger
    m, b, _ = engine()
    m.reset_tree()
    m._store(m._position_key(b), ({b.parse_san(s): .5 for s in ('e4', 'd4')}, 0.))
    root = m._acquire_root(b)
    leader, rival = root.children
    root.visit_count = 400
    rival.visit_count = 9
    rival.total_value = 5
    assert q_challenger(root, leader) is None
    rival.visit_count = 10
    rival.total_value = .05
    assert q_challenger(root, leader) is None
    rival.total_value = 1
    assert q_challenger(root, leader) is rival


def test_q_disagreement_keeps_search_running():
    m, b, _ = engine()
    m.reset_tree()
    m._store(m._position_key(b), ({b.parse_san(s): .5 for s in ('e4', 'd4')}, 0.))
    root = m._acquire_root(b)
    root.visit_count = 200
    for child, count in zip(root.children, (180,20)):
        child.visit_count = count
        child.is_expanded = True
        work = b.copy()
        work.push(child.move)
        m._store(m._position_key(work), ({}, 0.))
    root.children[1].total_value = 8
    assert m._run_simulations(root,b,64,time.monotonic()+2,competitive=True) == 64
    assert m.last_q_batches == 4 and not m.last_locked
    assert m.last_puct == pytest.approx(1.25 * m.c_puct)


def test_dynamic_batches_respect_configured_cap():
    m, b, root = engine()
    child = root.children[0]
    child.is_expanded = True
    position = b.copy()
    position.push(child.move)
    m._store(m._position_key(position), ({}, 0.))
    m.dynamic_batches = True
    m.full_search = True
    sizes = []
    m._run_simulations(root, b, 80, time.monotonic()+2, competitive=True,
                       on_batch=lambda n: sizes.append(n.visit_count))
    assert sizes == [8, 16, 32, 48, 64, 80]


def test_intensive_stable_vote_keeps_three_quarters():
    m, board, _ = engine()
    m.reset_tree()
    m.full_search = True
    m._store(m._position_key(board), ({board.parse_san('e4'): .999, board.parse_san('d4'): .001}, 0.))
    root = m._acquire_root(board)
    for child in root.children:
        child.is_expanded = True
        b = board.copy()
        b.push(child.move)
        m._store(m._position_key(b), ({}, 0.))
    done = m._run_simulations(root, board, 2048, time.monotonic()+5, competitive=True)
    assert m.last_locked and done == 1536


def test_root_quota_rescues_negative_first_evaluation():
    m, b, _ = engine()
    m.reset_tree()
    moves = list(b.legal_moves)
    late = moves[-1]
    m._store(m._position_key(b), ({x: float(x == moves[0]) for x in moves}, 0.))
    root = m._acquire_root(b)
    def predict(items):
        for pos, key in items:
            first = pos.move_stack[0]
            # One misleading evaluation, then a winning continuation.
            score = (-.5 if len(pos.move_stack) == 1 else 1.) if first == late else 0.
            value = score if pos.turn == b.turn else -score
            m._store(key, ({x: 1/pos.legal_moves.count() for x in pos.legal_moves}, value))
    m._evaluate_batch = predict
    seen = []
    m._run_simulations(root, b, 1024, time.monotonic()+5, competitive=True,
                       on_batch=lambda r: seen.append(r.children[-1].q_value))
    assert -.5 in seen and seen[-1] > .8
    assert root.best_move_by_visits() == late
    assert m.last_exploration['visited'] == len(moves)
    assert all(c.virtual_loss == 0 for c in root.children)
    assert not b.move_stack


def test_reused_visits_and_progressive_quota():
    from search.root_exploration import RootExploration
    m, b, _ = engine()
    m.reset_tree()
    m._store(m._position_key(b), ({x: .05 for x in b.legal_moves}, 0.))
    root = m._acquire_root(b)
    root.children[0].visit_count = 50
    plan = RootExploration(root.children, 12000, b)
    for _ in range(1500):
        batch = plan.batch(32)
        if not batch and not plan.pending:
            break
        for c in batch:
            c.visit_count += 1
    counts = sorted((c.visit_count for c in root.children), reverse=True)
    assert counts[4] >= 720 and counts[9] >= 220 and counts[17] >= 70 and min(counts) >= 20


def test_batch_plan_reacts_to_occupancy_uncertainty_and_deadline():
    from search.batching import BatchPlan

    plan = BatchPlan(128)
    assert [plan.choose(n, 2000) for n in (0, 16, 64)] == [8, 16, 32]
    for width in (32, 32, 64, 64):
        plan.observe(width, width, .01)
    assert plan.choose(256, 2000) == 128
    assert plan.choose(256, 2000, uncertain=True) == 64
    assert plan.choose(256, 40) == 32
    assert plan.choose(256, 7) == 7
    assert plan.choose(256, 2000, seconds=.02) == 16
    assert plan.choose(256, 2000, seconds=.01) == 0
    plan.observe(128, 40)
    assert plan.choose(256, 2000) == 64


def test_dynamic_batches_without_deadline_and_odd_cap():
    m, board, root = engine()
    m.batch_size = 45
    m.dynamic_batches = True
    child = root.children[0]
    child.is_expanded = True
    board_copy = board.copy()
    board_copy.push(child.move)
    m._store(m._position_key(board_copy), ({}, 0.))
    assert m._run_simulations(root, board, 513) == 513
    assert max(m.last_batch_sizes) == 45
    assert sum(k * v for k, v in m.last_batch_sizes.items()) == 513
    m.dynamic_batches = False
    m._run_simulations(root, board, 1)
    assert m.last_batch_sizes == {}
