from unittest.mock import Mock
import chess
import pytest

from search import endgames
from search.alpha_beta import Search
from search.mcts import MCTS


@pytest.mark.parametrize('wdl,win', [(-2, True), (0, False), (2, False), (-1, False)])
def test_partial_coverage_requires_proven_win(monkeypatch, wdl, win):
    b = chess.Board('7k/p7/8/8/3q4/8/P7/3Q2K1 w - - 0 1')
    def probe(position):
        if position.occupied.bit_count() == 5:
            return wdl
        raise KeyError
    tb = Mock()
    tb.probe_wdl.side_effect = probe
    tb.probe_dtz.side_effect = KeyError
    monkeypatch.setattr(endgames, 'tables', lambda: tb)
    assert endgames.table_move(b) == (b.parse_san('Qxd4+') if win else None)
    assert not b.move_stack


def test_mcts_probes_before_network(monkeypatch):
    b = chess.Board('7k/p7/8/8/3q4/8/P7/3Q2K1 w - - 0 1')
    engine = MCTS(Mock(), 'cpu', {}, [], None)
    engine.draw_on_threefold = True
    engine._store(engine._position_key(b), ({b.parse_san('Qxd4+'): 1.}, 0.))
    root = engine._acquire_root(b)
    probe = Mock(return_value=-1)
    monkeypatch.setattr('search.mcts.table_value', probe)
    assert engine._run_simulations(root, b, 4) == engine.last_table_hits == 4
    assert root.children[0].q_value == 1
    probe.assert_called_once()
    engine.model.assert_not_called()


def test_alpha_beta_stops_on_covered_child():
    b = chess.Board('7k/p7/8/8/3q4/8/P7/3Q2K1 w - - 0 1')
    move = b.parse_san('Qxd4+')
    search = Search(b, lambda *_: [move], Mock())
    search.table_probe = lambda position: -1
    assert search.run(4) == (2., move)
    assert search.stats['table_hits'] == 1
    search.evaluate.assert_not_called()
