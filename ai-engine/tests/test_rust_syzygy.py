"""Integration with real local Syzygy files and deliberately partial coverage."""
import shutil
from unittest.mock import Mock

import chess
import pytest
from config import paths
from search import endgames
from search.alpha_beta import Search
from search.mcts import MCTS
from training.common.encoding import encode_board_array
from search.tactical_kernels import key, reversible_keys

rust = pytest.importorskip('fastgame.mcts_rust')
pytestmark = pytest.mark.skipif(not hasattr(rust, 'Syzygy'), reason='Rebuild with Syzygy')
KQ = '7k/8/5K2/8/8/8/Q7/8 w - - 0 1'


@pytest.fixture
def native():
    tb = endgames.native_tables(endgames.table_value)
    if tb is None or tb.value(key(chess.Board(KQ)), 0) != 1:
        pytest.skip('Requires local KQvK and native probing')
    return tb


def test_empty_and_castling(tmp_path):
    tb = rust.Syzygy([tmp_path])
    assert tb.files == 0
    assert tb.value(key(chess.Board(KQ)), 0) is None
    b = chess.Board('7k/8/8/8/8/8/8/4K2R w K - 0 1')
    assert tb.value(key(b), 0) is None
    assert tb.root([key(b)], 0, None) is None


def test_only_wdl(tmp_path):
    source = paths.RESOURCES / 'syzygy' / 'KQvK.rtbw'
    if not source.exists():
        pytest.skip('Requires KQvK')
    shutil.copyfile(source, tmp_path / source.name)
    tb = rust.Syzygy([tmp_path])
    b = chess.Board('7k/8/8/8/8/8/Q7/4K3 w - - 0 1')
    assert tb.value(key(b), 0) == 1
    assert tb.value(key(b), 99) is None
    assert tb.root([key(b)], 98, None) is None
    # At 99 every legal move here reaches a claimable draw without DTZ.
    assert tb.root([key(b)], 99, None)[1] == 0


@pytest.mark.parametrize('fen', [
    KQ, '8/8/8/8/6k1/5p2/6p1/6K1 b - - 1 74',
    '7k/8/8/3pP3/4K3/8/8/8 w - d6 0 1',
    '7k/P7/8/8/8/8/8/4K3 w - - 0 1',
    '7k/8/8/8/8/8/PPPP4/4K3 w - - 0 1',
])
def test_local_parity(native, monkeypatch, fen):
    tb = endgames.tables()
    monkeypatch.setattr(tb, 'native', None)
    board = chess.Board(fen)
    if endgames.table_value(board) is None:
        pytest.skip('Missing local material class')
    for b in (board, board.mirror()):
        for half in (0, 1, 96, 99):
            b.halfmove_clock = half
            assert native.value(key(b), half) == endgames.table_value(b)
            result = native.root(reversible_keys(b), half, None)
            assert (chess.Move(*result[0]) if result else None) == endgames.table_move(b)


def test_native_mcts_skips_leaf_board(native, monkeypatch):
    board = chess.Board(KQ)
    move = board.parse_san('Kf7')
    m = MCTS(Mock(), 'cpu', {}, [], encode_board_array)
    m.rust_tree = m.rust_board = m.rust_rollouts = m.rust_pipeline = True
    m.draw_on_threefold = True
    m._store(m._position_key(board), ({move: 1.}, 0.))
    root = m._acquire_root(board)
    monkeypatch.setattr(m, '_leaf_board', Mock(side_effect=AssertionError('Python leaf')))
    assert m._run_simulations(root, board, 4) == m.last_table_hits == 4
    assert root.children[0].q_value == 1
    m._leaf_board.assert_not_called()


def test_alpha_table_hit_without_python_push(native, monkeypatch):
    board = chess.Board(KQ)
    move = board.parse_san('Kf7')
    s = Search(board, lambda *_: [move], Mock(side_effect=AssertionError('network')))
    s.native = True
    s.table_probe = endgames.table_value
    monkeypatch.setattr(board, 'push', Mock(side_effect=AssertionError('Python push')))
    assert s.run(4) == (2., move)
    assert s.stats['table_hits'] == 1
    board.push.assert_not_called()
