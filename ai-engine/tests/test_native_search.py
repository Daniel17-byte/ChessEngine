import json
import random
from pathlib import Path

import chess
import numpy as np
import pytest

native = pytest.importorskip("fastgame.search")
encoder = pytest.importorskip("fastgame.board_encode")
from training.common.encoding import _encode_board_numpy
from search.mcts import _PythonNode
from training.supervised.train_csv import build_chunk_tensors


def positions():
    for fen in [
        "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
        "4k3/P7/8/8/8/8/7p/4K3 w - - 0 1",
        "8/8/8/R2pP2k/8/8/8/K7 w - d6 0 1",
        "7k/8/5K2/8/8/8/6Q1/8 w - - 0 1",
        "5k2/8/8/8/8/8/8/4K2R w K - 0 1",
        "6k1/8/8/8/8/8/6B1/K5R1 w - - 0 1",
    ]:
        board = chess.Board(fen)
        yield board
        yield board.mirror()
    rng = random.Random(27)
    for _ in range(4):
        board = chess.Board()
        for _ in range(75):
            if board.is_game_over():
                break
            yield board.copy()
            board.push(rng.choice(list(board.legal_moves)))


def test_native_mate_matches_exhaustive_search():
    for board in positions():
        fen = board.fen()
        expected = None
        for move in board.legal_moves:
            board.push(move)
            mate = board.is_checkmate()
            board.pop()
            if mate:
                expected = move
                break
        assert native.mate_in_one(board, board.king(not board.turn)) == expected
        assert board.fen() == fen


def test_native_encoding_mapping_and_csv_mask():
    names = json.loads((Path(__file__).parents[1] / "resources/move_mapping.json").read_text())
    mapping = {name: i for i, name in enumerate(names)}
    index = native.MoveIndex(mapping)
    boards = list(positions())
    batch = encoder.encode_board_batch(boards)
    scores = np.arange(len(names), dtype=np.float32)
    for i, board in enumerate(boards):
        expected = _encode_board_numpy(board)
        np.testing.assert_array_equal(batch[i], expected)
        np.testing.assert_array_equal(encoder.encode_board_array(board), expected)
        moves = list(board.legal_moves)
        assert index.indices(moves, len(names)) == [(m, mapping[m.uci()]) for m in moves if m.uci() in mapping]
        np.testing.assert_array_equal(index.gather(moves, scores), [mapping.get(m.uci(), -np.inf) for m in moves])
    args = boards, [0]*len(boards), [0.]*len(boards), mapping, len(names), True
    assert build_chunk_tensors(*args)[3].equal(build_chunk_tensors(*args, move_index=index)[3])


def test_native_tree_matches_reference():
    roots = [_PythonNode(), native.Node()]
    rng = random.Random(47)
    priors = {m: rng.random() for m in chess.Board().legal_moves}
    roots[0].children = [_PythonNode(roots[0], m, p) for m, p in priors.items()]
    roots[1].expand(priors)
    for _ in range(300):
        a, b = [root.best_child(.75) for root in roots]
        assert a.move == b.move
        assert a.ucb_score(.75) == pytest.approx(b.ucb_score(.75))
        v = rng.uniform(-1, 1)
        a.virtual_loss += 1
        roots[0].virtual_loss += 1
        b.adjust_loss(1)
        assert a.q_value == pytest.approx(b.q_value)
        a.virtual_loss -= 1
        roots[0].virtual_loss -= 1
        b.adjust_loss(-1)
        a.visit_count += 1
        a.total_value -= v
        roots[0].visit_count += 1
        roots[0].total_value += v
        b.backup(v)
        assert roots[0].best_move_by_visits() == roots[1].best_move_by_visits()
