import chess
from evaluation.benchmarks.admin_suite import SIZES, positions, summary


def test_suite_inventory_and_references():
    for suite, total in SIZES.items():
        rows = list(positions(suite))
        assert len(rows) == total
        for category, board, target, original, clocks in rows:
            assert not board.is_game_over()
            for uci in (target, original):
                if uci:
                    assert chess.Move.from_uci(uci) in board.legal_moves
            if category == 'Lichess':
                assert clocks[0]['wtime'] > 0 and clocks[0]['btime'] > 0
                assert board.move_stack


def test_position_metrics():
    row = dict(category='opening', ms=10, budget=20, move='e2e4', best='e2e4', original=None,
               solution=None, nodes=10, simulations=0, loss=0, missedMate=False)
    result = summary([row, dict(row, category='mateIn2', ms=30, move='d2d4', loss=200,
                                missedMate=True, solution='e2e4')])
    assert result['acpl'] == 100 and result['best'] == 50 and result['p95'] == 30
    assert result['blunders'] == result['over'] == result['targets'] == result['missedMate'] == 1
    assert result['categories']['opening']['best'] == 100
