from unittest.mock import Mock

import chess
import chess.engine
import pytest

from evaluation.benchmarks.compare_search import judge
from search import endgames


def test_judge_black_mate_and_shared_move():
    board = chess.Board()
    board.push_san("e4")
    engine = Mock()
    engine.analyse.side_effect = [
        dict(pv=[board.parse_san(move)], score=chess.engine.PovScore(score, chess.WHITE))
        for move, score in [('e5', chess.engine.Cp(-20)), ('c5', chess.engine.Cp(15)),
                            ('a5', chess.engine.Mate(3))]
    ]
    rows = {k: dict(move=m) for k, m in enumerate(['c7c5', 'c7c5', 'a7a5'])}
    result = judge(engine, board, {str(k): v for k,v in rows.items()}, 12)
    assert result['0']['loss_cp'] == result['1']['loss_cp'] == 35
    assert result['2']['loss_cp'] is None
    assert engine.analyse.call_count == 3


@pytest.mark.parametrize('clock, expected', [(0, -1), (96, -1), (97, 0)])
def test_leaf_table_clock(monkeypatch, clock, expected):
    board = chess.Board(f'7k/8/5K2/8/8/8/Q7/8 b - - {clock} 1')
    tb = Mock()
    monkeypatch.setattr(endgames, 'tables', lambda: tb)
    tb.probe_wdl.return_value = -2
    tb.probe_dtz.return_value = -4
    assert endgames.table_value(board) == expected
    tb.probe_wdl.side_effect = KeyError
    assert endgames.table_value(board) is None
