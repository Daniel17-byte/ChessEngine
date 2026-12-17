from collections import Counter
import json

import chess

from evaluation.benchmarks.build_suite import GROUPS, SUITE
from evaluation.benchmarks.suite_report import summary


def test_suite_balance_and_legality():
    cases = json.loads(SUITE.read_text())
    assert len({c['source'] for c in cases}) == len(cases) == 500
    seen = set()
    groups = Counter()
    for case in cases:
        b = chess.Board(case['fen'])
        assert b.is_valid() and not b.is_game_over() and b.legal_moves.count() >= 2
        seen.add(b._transposition_key())
        groups[case['category'], b.turn] += 1
        if case['category'] in ('tactics', 'defense'):
            assert b.parse_uci(case['solution']) in b.legal_moves
    assert len(seen) == 500
    assert groups == {(g,c): 50 for g in GROUPS for c in chess.COLORS}


def test_paired_cp_and_mate_accounting():
    row = dict(move='e2e4', stats={}, depth=5, ms=50, match=False, score='+10', loss_cp=25)
    normal = dict(off=row, on=dict(row, loss_cp=0), reference='+35', solution=None)
    mate = dict(off=dict(row, score='#+1', loss_cp=None), on=row, reference='#+1', solution='e2e4')
    result = summary([normal, mate])
    assert result['cp_pairs'] == 1
    assert result['paired_bootstrap_95_cp'] == [-25, -25]
    assert result['on']['missed_winning_mate'] == 1
    assert result['off']['missed_winning_mate'] == 0
    assert result['on']['puzzle_first_move'] == 1
