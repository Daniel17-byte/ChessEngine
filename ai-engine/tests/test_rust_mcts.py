"""Parity of the optional Rust backend with python-chess and seeded MCTS."""
import random
from unittest.mock import Mock

import chess
import numpy as np
import pytest
import torch

from search.mcts import MCTS

rust = pytest.importorskip("fastgame.mcts_rust")


def test_ordered_move_batches_and_terminal_states():
    boards = [chess.Board(fen) for fen in (
        'r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1',
        '4k3/P7/8/8/8/8/7p/4K3 w - - 0 1',
        '4r2k/3P2pp/8/8/8/8/5PPP/6K1 w - - 0 1',
        '8/8/8/R2pP2k/8/8/8/K7 w - d6 0 1',
        '7k/8/8/3pP3/4K3/8/8/8 w - d6 0 1',
        '7k/6Q1/6K1/8/8/8/8/8 b - - 0 1',
        '7k/5Q2/6K1/8/8/8/8/8 b - - 0 1',
    )]
    boards += [b.mirror() for b in boards]
    rng = random.Random(165)
    for _ in range(10):
        b = chess.Board()
        for _ in range(90):
            if b.is_game_over():
                break
            boards.append(b.copy(stack=False))
            b.push(rng.choice(list(b.legal_moves)))
    keys = [MCTS._position_key(b) for b in boards]
    from training.common.encoding import _encode_board_numpy
    encoded = np.frombuffer(rust.encode_batch(keys), dtype=np.float32).reshape(-1, 18, 8, 8)
    np.testing.assert_array_equal(encoded, np.stack([_encode_board_numpy(b) for b in boards]))
    rows = rust.legal_batch(keys, chess.Move)
    for board, key, moves in zip(boards, keys, rows, strict=True):
        assert moves == list(board.legal_moves), board.fen()
        assert rust.has_moves(key) == bool(moves)


def test_draws_and_fallback():
    engine = MCTS(Mock(), 'cpu', {}, [], None)
    engine.rust = rust
    b = chess.Board()
    for _ in range(2):
        for uci in 'g1f3 g8f6 f3g1 f6g8'.split():
            b.push_uci(uci)
    assert not engine._terminal(b, engine._position_key(b))
    engine.draw_on_threefold = True
    assert engine._terminal(b, engine._position_key(b))
    b = chess.Board()
    b.halfmove_clock = 150
    assert engine._terminal(b, engine._position_key(b))
    assert rust.legal_batch([engine._position_key(chess.Board.empty())], chess.Move) == [None]
    engine.rust = Mock()
    variant = chess.Board.from_chess960_pos(478)
    assert not engine._terminal(variant, engine._position_key(variant))
    engine.rust.has_moves.assert_not_called()


@pytest.mark.parametrize('competitive', [False, True])
@pytest.mark.parametrize('rust_tree', [False, True])
def test_root_statistics_identical(competitive, rust_tree):
    class Fixed(torch.nn.Module):
        def forward(self, x):
            return torch.zeros(len(x), 1), torch.full((len(x), 1), .2)

    engine = MCTS(Fixed(), torch.device('cpu'), {}, [], lambda b: np.zeros((18,8,8), np.float32))
    engine.rust_rollouts = engine.rust_board = engine.rust_pipeline = True
    engine.rust_tree = rust_tree
    engine.draw_on_threefold = competitive
    b = chess.Board()
    results = []
    state = np.random.get_state()
    try:
        for backend in (None, rust):
            engine.rust = backend
            engine.reset_tree()
            engine.clear_cache()
            np.random.seed(42)
            root = engine._acquire_root(b, add_noise=not competitive)
            engine._run_simulations(root, b, 256, competitive=competitive)
            results.append([(c.move, c.visit_count, c.total_value) for c in root.children])
    finally:
        np.random.set_state(state)
    assert results[0] == results[1]


@pytest.mark.parametrize('fen,line', [
    (chess.STARTING_FEN, 'g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1 f6g8'),
    ('r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1', 'e1g1 e8c8 f1f7'),
    ('7k/8/8/3pP3/4K3/8/8/8 w - d6 0 1', 'e5d6 h8g7 d6d7 g7f6 d7d8q'),
])
def test_rollout_snapshots_preserve_history(fen, line):
    moves = line.split()
    board = chess.Board(fen)
    results = []
    for enabled in (False, True):
        m = MCTS(Mock(), 'cpu', {}, [], None)
        m.rust = rust
        m.rust_rollouts = enabled
        m.draw_on_threefold = True
        trace = []

        def predict(items):
            for pos, key in items:
                trace.append((pos.fen(), tuple(pos.move_stack)))
                depth = len(pos.move_stack)
                move = pos.parse_uci(moves[depth]) if depth < len(moves) else next(iter(pos.legal_moves))
                m._store(key, ({move: 1.}, .25))

        m._evaluate_batch = predict
        root = m._acquire_root(board)
        for _ in range(len(moves)):
            assert m._run_simulations(root, board, 1) == 1
        m.reset_tree()
        root = m._acquire_root(board)
        assert m._run_simulations(root, board, len(moves)) == len(moves)
        results.append((trace, root.total_value, m.cache_hits, m.cache_misses))
        assert not board.move_stack
    assert results[0] == results[1]


def test_native_tree_backup_ranking_and_detach():
    root = rust.Node()
    moves = list(chess.Board().legal_moves)[:3]
    root.expand(dict.fromkeys(moves, 1 / 3))
    first, second, third = root.children
    assert root.best_child() is first
    first.adjust_loss(1)
    assert root.best_child() is second
    first.adjust_loss(-1)
    for child, count, value in [(first, 12, 0.), (second, 8, -.5), (third, 7, -1.)]:
        for _ in range(count):
            child.backup(value)
    assert root.visit_count == 27 and root.total_value == -11.
    assert tuple(root.leaders()) == (first, second, second)
    assert root.best_move_by_visits() == moves[0]
    first.parent = None
    first.backup(.5)
    assert root.visit_count == 27 and first.total_value == -.5


def test_native_tree_is_collectable():
    import gc
    import weakref

    root = rust.Node()
    move = Mock()
    ref = weakref.ref(move)
    root.expand({move: 1.})
    del root, move
    gc.collect()
    assert ref() is None


def test_native_table_fifo_and_transpositions():
    from search.transpositions import Predictions

    table = Predictions(rust.Predictions, 2)
    a, b = chess.Board(), chess.Board()
    for board, line in ((a, 'g1f3 g8f6 b1c3 b8c6'), (b, 'b1c3 b8c6 g1f3 g8f6')):
        for uci in line.split():
            board.push_uci(uci)
    key = MCTS._position_key
    table[key(a)] = ({}, .5)
    assert table[key(b)] == ({}, .5)
    table[key(b)] = ({}, .25)
    assert len(table) == 1
    b.turn = not b.turn
    table[key(b)] = ({}, -.5)
    assert table[key(a)] == ({}, .25)
    b.castling_rights = 0
    table[key(b)] = ({}, .1)
    assert key(a) not in table and len(table) == 2
    assert table.copy()[key(b)] == ({}, .1)
    table.clear()
    assert not table


def test_native_table_cannot_override_repetition(monkeypatch):
    monkeypatch.setenv('CHESS_RUST_TT', '1')
    engine = MCTS(Mock(), 'cpu', {}, [], None)
    engine.rust = rust
    engine._cache = engine.new_cache()
    engine.draw_on_threefold = True
    board = chess.Board()
    key = engine._position_key(board)
    engine._store(key, ({}, .95))
    for uci in 'g1f3 g8f6 f3g1 f6g8'.split() * 2:
        board.push_uci(uci)
    leaf = rust.Node()
    assert engine._resolve_leaf(leaf, board, {}) is None
    assert leaf.visit_count == 1 and leaf.total_value == 0.
    assert engine.cache_hits == 0 and engine._cache[key][1] == .95


def test_lazy_edges_keep_selected_node_and_order():
    root = rust.Node()
    moves = list(chess.Board().legal_moves)
    root.expand(dict.fromkeys(moves, .05))
    selected = root.best_child()
    selected.adjust_loss(1)
    assert root.best_child().move == moves[1]
    selected.adjust_loss(-1)
    assert [c.move for c in root.children] == moves
    assert selected is root.children[0]


def check_native_path(board, moves, threefold=True):
    """Run one selected line, comparing its leaf with a full python-chess replay."""
    cursor = board.copy(stack=board.halfmove_clock)
    keys = [MCTS._position_key(cursor)]
    while cursor.move_stack:
        cursor.pop()
        keys.append(MCTS._position_key(cursor))
    runner = rust.Rollouts()
    assert runner.set_board(keys[::-1], board.halfmove_clock, board.fullmove_number,
                            board.promoted, threefold)
    expected = board.copy()
    node = root = rust.Node()
    for uci in moves:
        move = expected.parse_uci(uci)
        expected.push(move)
        node.expand({move: 1.})
        node = node.children[0]
    m = MCTS(Mock(), 'cpu', {}, [], None)
    m.draw_on_threefold = threefold
    key = m._position_key(expected)
    seen = []

    def resolve(leaf, position, tables, pos_key):
        assert leaf is node
        assert pos_key == key == m._position_key(position)
        assert position.fen(en_passant='fen', promoted=True) == expected.fen(en_passant='fen', promoted=True)
        seen.append(position)
        leaf.backup(.25)

    m._resolve_nonterminal = resolve
    assert runner.batch(m, root, board, 1, [], None, {}, None) == (1, False)
    terminal = expected.is_game_over() or (threefold and (expected.is_repetition(3) or expected.is_fifty_moves()))
    assert m._terminal(expected, key) == terminal
    assert bool(seen) == (not terminal)
    assert node.total_value == (1. if expected.is_checkmate() else 0. if terminal else -.25)


@pytest.mark.parametrize('fen,line', [
    ('r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1', 'e1c1 e8g8'),
    ('7k/8/8/3pP3/4K3/8/8/8 w - d6 0 1', 'e5d6'),
    ('7k/P7/8/8/8/8/1p6/4K3 w - - 0 48', 'a7a8n b2b1q'),
    ('7k/8/5KQ1/8/8/8/8/8 w - - 149 80', 'g6g7'),
    ('7k/8/5KQ1/8/8/8/8/8 w - - 149 80', 'g6g5'),
    ('7k/8/5KQ1/8/8/8/8/8 w - - 99 80', 'g6g5'),
    ('7k/8/5KQ1/8/8/8/8/8 w - - 99 80', 'g6g7'),
    ('7k/8/5KQ1/8/8/8/P7/8 w - - 99 80', 'a2a4'),
    ('7k/8/5KQ1/6r1/8/8/8/8 w - - 99 80', 'g6g5'),
    ('7k/8/5KQ1/8/8/8/8/8 w - - 0 1', 'g6f7'),
    ('7k/8/8/8/8/8/3r4/2B1K3 w - - 0 1', 'c1d2'),
])
def test_native_board_special_moves(fen, line):
    for competitive in (True, False):
        check_native_path(chess.Board(fen), line.split(), competitive)


@pytest.mark.parametrize('threefold', [True, False])
def test_native_board_repetition_crosses_search_root(threefold):
    b = chess.Board()
    cycle = 'g1f3 g8f6 f3g1 f6g8'.split()
    for uci in cycle + cycle[:2]:
        b.push_uci(uci)
    check_native_path(b, cycle[2:], threefold)
    if not threefold:
        check_native_path(b, cycle[2:] + cycle * 2, False)


def test_native_board_random_positions():
    rng = random.Random(37)
    for _ in range(50):
        b = chess.Board()
        for _ in range(rng.randrange(50)):
            if b.is_game_over():
                break
            b.push(rng.choice(list(b.legal_moves)))
        root = b.copy()
        moves = []
        for _ in range(12):
            if b.is_game_over():
                break
            move = rng.choice(list(b.legal_moves))
            moves.append(move.uci())
            b.push(move)
        check_native_path(root, moves)


def test_native_policy_missing_promotions():
    from core.chess_ai import inference_policy, move_list
    b = chess.Board('4r2k/3P2pp/8/8/8/8/5PPP/6K1 w - - 0 1')
    model = Mock(side_effect=lambda x: torch.zeros(len(x), len(move_list)))
    engine = MCTS(model, torch.device('cpu'), inference_policy.mapping, move_list,
                  lambda b: np.zeros((18, 8, 8), np.float32))
    engine.rust = rust
    engine.extension = inference_policy
    key = engine._position_key(b)
    engine._evaluate_batch([(b, key)])
    reference = engine._cache[key]
    engine.clear_cache()
    engine._evaluate_native([(b, key)])
    assert engine._cache[key] == reference
    assert all(reference[0][m] > 0 for m in inference_policy.extra)


def test_native_pipeline_releases_losses_on_failure():
    pytest.importorskip('fastgame.board_encode')
    b = chess.Board()
    m = MCTS(Mock(side_effect=TimeoutError), torch.device('cpu'), {}, [], None)
    m.rust = rust
    m.rust_tree = m.rust_board = m.rust_pipeline = m.rust_rollouts = m.rust_tt = True
    m._cache = m.new_cache()
    m._store(m._position_key(b), (dict.fromkeys(b.legal_moves, .05), 0.))
    root = m._acquire_root(b)
    with pytest.raises(TimeoutError):
        m._run_simulations(root, b, 8)
    assert m.last_native_pipeline and not root.virtual_loss
    assert all(not child.virtual_loss for child in root.children)
    assert not root.visit_count and not b.move_stack


def test_native_features_reject_invalid_en_passant():
    key = MCTS._position_key(chess.Board())
    with pytest.raises(ValueError):
        rust.encode_batch([(*key[:-1], 64)])


def test_pipeline_restores_board_for_promotion_extension():
    pytest.importorskip('fastgame.board_encode')
    from core.chess_ai import inference_policy, move_list

    board = chess.Board('4r2k/3P2pp/8/8/8/8/5PPP/6K1 b - - 0 1')
    move = board.parse_uci('h7h6')
    model = Mock(side_effect=lambda x: torch.zeros(len(x), len(move_list)))
    m = MCTS(model, torch.device('cpu'), inference_policy.mapping, move_list, None)
    m.extension = inference_policy
    m.rust = rust
    m.rust_tree = m.rust_board = m.rust_pipeline = m.rust_rollouts = True
    m._store(m._position_key(board), ({move: 1.}, 0.))
    root = m._acquire_root(board)
    m._run_simulations(root, board, 1)
    assert m.last_native_pipeline
    board.push(move)
    priors, _ = m._cache[m._position_key(board)]
    assert all(priors[extra] > 0 for extra in inference_policy.extra)
