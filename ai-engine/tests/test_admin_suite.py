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


def test_paired_diagnostics_and_order_guard():
    import pytest
    from evaluation.benchmarks.diagnostics import compare
    old = [dict(fen=str(i), category='test', budget=500, loss=100) for i in range(10)]
    new = [dict(x, loss=25) for x in old]
    result = compare(old, new)
    assert result['interval'] == [-75, -75] and result['verdict'] == 'improved'
    assert compare(new, old)['verdict'] == 'regressed'
    assert compare(old, old)['verdict'] == 'inconclusive'
    with pytest.raises(ValueError):
        compare(old, new[::-1])


def test_coverage_counts_moves_and_distinguishes_unmeasured():
    from evaluation.benchmarks.diagnostics import metrics
    rows = [dict(loss=30, move='a', best='b', rootTotal=10, rootSeen=10,
                 repliesTotal=20, repliesSeen=10, reviewDepth=3, initial='b'),
            dict(loss=0, move='a', best='a', rootTotal=20, rootSeen=5)]
    report = metrics(rows)
    assert report['rootCoverage'] == report['repliesCoverage'] == 50
    assert report['overrideLost'] == 1 and report['reviewed'] == 1
    assert 'repliesCoverage' not in metrics([dict(loss=0)])


def test_persistent_previous_comparison(tmp_path):
    import json
    from evaluation.benchmarks.diagnostics import previous_comparison
    from runtime.training_runs import RunStore
    store = RunStore(tmp_path)
    config = dict(suite='quick', model='test')
    old = store.create('positions-v1', config)
    meta = dict(suiteHash='suite', judgeName='sf')
    rows = [dict(fen='x', category='test', budget=2000, loss=10)]
    (tmp_path/old['id']/'report.json').write_text(json.dumps(dict(cases=rows)))
    store.update(old['id'], status='completed', metrics=meta)
    current = tmp_path / 'current'
    assert previous_comparison(current, config, meta, rows)['previous'] == old['id']
    assert previous_comparison(current, config, dict(meta, judgeName='other'), rows) is None
