import csv
import json

import chess
import pytest
from datasets.preparation.prepare_dataset import prepare_dataset, assign_split


def fixture_data(tmp_path):
    ids = {split: next(str(i) for i in range(1000) if assign_split(str(i), 1234, .1, .1) == split)
           for split in ('train', 'validation', 'test')}
    rows = []
    moves = []
    for split, first, reply in [('train', 'e2e4', 'e7e5'), ('validation', 'd2d4', 'd7d5'), ('test', 'c2c4', 'c7c5')]:
        board = chess.Board()
        rows.append([board.fen(), first, '1-0', ids[split]])
        board.push_uci(first)
        rows.append([board.fen(), reply, '1-0', ids[split]])
        moves += [first, reply]
    rows.append(rows[1])
    source = tmp_path / 'source.csv'
    mapping = tmp_path / 'mapping.json'
    mapping.write_text(json.dumps(moves))
    write_rows(source, rows)
    return source, mapping, rows


def write_rows(path, rows):
    with path.open('w', newline='') as out:
        writer = csv.writer(out)
        writer.writerow(['FEN', 'Move', 'Result', 'GameId'])
        writer.writerows(rows)


def test_disjoint_games_positions_and_reproducible_output(tmp_path):
    source, mapping, rows = fixture_data(tmp_path)
    first = prepare_dataset(source, tmp_path / 'first', mapping)
    assert first['input_rows'] == 7 and first['retained_rows'] == 4
    assert first['shared_positions'] == 0
    positions, games = {}, {}
    for split in ('train', 'validation', 'test'):
        with (tmp_path / 'first' / f'{split}.csv').open() as handle:
            output = list(csv.DictReader(handle))
        positions[split] = {' '.join(row['FEN'].split()[:4]) for row in output}
        games[split] = {row['GameId'] for row in output}
        assert all(row['Split'] == split for row in output)
    for a, b in [('train', 'validation'), ('train', 'test'), ('validation', 'test')]:
        assert positions[a].isdisjoint(positions[b])
        assert games[a].isdisjoint(games[b])
    write_rows(source, list(reversed(rows)))
    second = prepare_dataset(source, tmp_path / 'second', mapping)
    assert first['files'] == second['files']
    assert first['source_sha256'] != second['source_sha256']


def test_conflicting_result_does_not_publish_partial_bundle(tmp_path):
    source, mapping, rows = fixture_data(tmp_path)
    rows.append([*rows[0][:2], '0-1', rows[0][3]])
    write_rows(source, rows)
    with pytest.raises(ValueError, match='Conflicting'):
        prepare_dataset(source, tmp_path / 'output', mapping)
    assert not (tmp_path / 'output').exists()
    assert not list(tmp_path.glob('.prepare-*'))


def test_existing_version_never_overwritten(tmp_path):
    source, mapping, _ = fixture_data(tmp_path)
    destination = tmp_path / 'output'
    prepare_dataset(source, destination, mapping)
    saved = (destination / 'manifest.json').read_bytes()
    with pytest.raises(ValueError, match='already exists'):
        prepare_dataset(source, destination, mapping)
    assert (destination / 'manifest.json').read_bytes() == saved


def test_empty_holdout_does_not_publish_bundle(tmp_path):
    source, mapping, rows = fixture_data(tmp_path)
    write_rows(source, rows[:2])
    with pytest.raises(ValueError, match='empty after filtering'):
        prepare_dataset(source, tmp_path / 'output', mapping)
    assert not (tmp_path / 'output').exists()


def test_trainer_and_auditor_respect_explicit_split(tmp_path, monkeypatch):
    import training.supervised.train_csv as trainer
    from datasets.validation.audit_dataset import audit_dataset
    source, mapping, _ = fixture_data(tmp_path)
    prepare_dataset(source, tmp_path / 'output', mapping)
    # Include test rows to ensure even accidental combined inputs cannot train on them.
    with (tmp_path / 'combined.csv').open('w', newline='') as out:
        writer = csv.writer(out)
        writer.writerow(['FEN', 'Move', 'Result', 'GameId', 'Split'])
        for split in ('train', 'validation', 'test'):
            with (tmp_path / 'output' / f'{split}.csv').open() as handle:
                reader = csv.reader(handle)
                next(reader)
                writer.writerows(reader)
    labels = {move: i for i, move in enumerate(json.loads(mapping.read_text()))}
    monkeypatch.setattr(trainer, 'build_chunk_tensors', lambda boards, labels, values, *args: (labels, values))
    for split, expected in [('train', {labels['e2e4'], labels['e7e5']}), ('val', {labels['d7d5']})]:
        chunks = list(trainer.iterate_csv_chunks(tmp_path / 'combined.csv', labels, len(labels), 128,
                      'uci', 'utf-8', None, 0, split, .9, 999, True, False))
        assert set(chunks[0][0][0]) == expected
    report = audit_dataset(tmp_path / 'combined.csv', mapping, seed=999, val_fraction=.9)
    assert report['eligible_split_rows'] == {'train': 2, 'validation': 1, 'test': 1, 'unknown': 0}
    assert report['duplicates']['train_validation_shared_positions'] == 0
    assert report['duplicates']['test_development_shared_positions'] == 0
