import csv
import json

import chess
import pytest
from datasets.validation.audit_dataset import audit_dataset
from datasets.preparation.dataset_split import game_is_validation


def dataset(tmp_path, rows, columns=('FEN', 'Move', 'Result', 'GameId')):
    path = tmp_path / 'sample.csv'
    with path.open('w', newline='') as out:
        writer = csv.writer(out)
        writer.writerow(columns)
        writer.writerows(rows)
    mapping = tmp_path / 'mapping.json'
    mapping.write_text(json.dumps(['e2e4', 'd2d4', 'e7e5']))
    return path, mapping


def test_overlap_ignores_clocks_and_split_survives_reorder(tmp_path):
    train_id = next(str(i) for i in range(100) if not game_is_validation(str(i), 1234, .5))
    val_id = next(str(i) for i in range(100) if game_is_validation(str(i), 1234, .5))
    board = chess.Board()
    later_clock = board.fen().rsplit(' ', 2)[0] + ' 5 9'
    rows = [[board.fen(), 'e4', '1-0', train_id], [later_clock, 'e2e4', '1-0', val_id]]
    path, mapping = dataset(tmp_path, rows)
    before = path.read_bytes()
    first = audit_dataset(path, mapping, val_fraction=.5)
    assert path.read_bytes() == before
    assert first['eligible_split_rows'] == {'train': 1, 'validation': 1, 'unknown': 0}
    assert first['duplicates']['train_validation_shared_positions'] == 1
    assert first['duplicates']['repeated_example_rows'] == 1
    dataset(tmp_path, list(reversed(rows)))
    second = audit_dataset(path, mapping, val_fraction=.5)
    assert second['duplicates'] == first['duplicates']
    assert second['eligible_split_rows'] == first['eligible_split_rows']


def test_legacy_prefix_does_not_claim_full_audit_or_reliable_split(tmp_path):
    path, mapping = dataset(tmp_path, [[chess.STARTING_FEN, 'e4']] * 3, ('FEN', 'Move'))
    report = audit_dataset(path, mapping, max_rows=2)
    assert report['complete_scan'] is False
    assert report['counts']['rows'] == 2
    assert report['counts']['policy_usable'] == 2
    assert report['counts']['value_usable'] == 0
    assert report['eligible_split_rows']['unknown'] == 2
    assert any('No GameId' in warning for warning in report['warnings'])
    assert any('No Result' in warning for warning in report['warnings'])
    assert audit_dataset(path, mapping, max_rows=3)['complete_scan'] is True


def test_invalid_rows_and_conflicting_game_results(tmp_path):
    path, mapping = dataset(tmp_path, [
        [chess.STARTING_FEN, 'e4', '1-0', 'same'],
        [chess.STARTING_FEN, 'd4', '0-1', 'same'],
        ['bad fen', 'e4', '1-0', 'bad'],
        [chess.STARTING_FEN, 'e5', '1-0', 'illegal'],
        [chess.STARTING_FEN, 'Nf3', '1-0', 'unmapped'],
        [chess.STARTING_FEN, 'e4', '*', ''],
        [chess.STARTING_FEN, 'e4'],
    ])
    report = audit_dataset(path, mapping)
    assert report['duplicates']['games_with_conflicting_results'] == 1
    for kind in ('invalid_fen', 'invalid_move', 'unmapped_move', 'invalid_result', 'empty_game_id', 'malformed_row'):
        assert report['counts'][kind] == 1
    assert report['counts']['policy_usable'] == 3
    assert report['counts']['value_usable'] == 2


def test_illegal_board_is_rejected_even_with_parseable_fen(tmp_path):
    path, mapping = dataset(tmp_path, [['8/8/8/8/8/8/4P3/8 w - - 0 1', 'e2e4', '1-0', 'x']])
    assert audit_dataset(path, mapping)['counts']['invalid_fen'] == 1


@pytest.mark.parametrize('fraction', [0, 1, -.1, float('nan')])
def test_reject_invalid_split(tmp_path, fraction):
    path, mapping = dataset(tmp_path, [])
    with pytest.raises(ValueError, match='val_fraction'):
        audit_dataset(path, mapping, val_fraction=fraction)
