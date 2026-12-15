"""Build immutable train/validation/test CSVs with disjoint games and positions."""
from config import paths as layout
import argparse
import csv
import hashlib
import json
import math
import os
import sqlite3
import tempfile
from pathlib import Path

import chess
from datasets.validation.audit_dataset import RESULTS, sha256
from runtime.job_supervisor import atomic_json

COLUMNS = ['FEN', 'Move', 'Result', 'GameId', 'Split']
SPLITS = ('train', 'validation', 'test')


def assign_split(game_id, seed, validation_fraction, test_fraction):
    value = int.from_bytes(hashlib.sha256(f'{seed}:{game_id}'.encode()).digest()[:4], 'big') / 2**32
    if value < validation_fraction:
        return 'validation'
    if value < validation_fraction + test_fraction:
        return 'test'
    return 'train'


def prepare_dataset(source, destination, mapping, seed=1234, validation_fraction=.1, test_fraction=.1):
    source, destination, mapping = Path(source), Path(destination), Path(mapping)
    if (not all(math.isfinite(f) and 0 < f < 1 for f in (validation_fraction, test_fraction))
            or validation_fraction + test_fraction >= 1):
        raise ValueError('Fractions must be positive and sum to less than one')
    if destination.exists():
        raise ValueError('Output directory already exists; choose a new version')
    before = source.stat()
    source_hash = sha256(source)
    mapping_bytes = mapping.read_bytes()
    legal_mapping = set(json.loads(mapping_bytes))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.prepare-', dir=destination.parent) as temporary:
        stage = Path(temporary)
        bundle = stage / 'bundle'
        bundle.mkdir()
        with sqlite3.connect(str(stage / 'index.sqlite')) as db:
            db.executescript('''
                CREATE TABLE games (id TEXT PRIMARY KEY, result TEXT, split TEXT);
                CREATE TABLE rows (fen TEXT, move TEXT, result TEXT, game TEXT, split TEXT, position TEXT,
                                   PRIMARY KEY(game, fen, move, result));
                CREATE INDEX by_position ON rows(position, split);
            ''')
            input_rows = 0
            with source.open(newline='', encoding='utf-8-sig') as handle:
                reader = csv.DictReader(handle)
                columns = reader.fieldnames or []
                if not {'FEN', 'Move', 'Result', 'GameId'} <= set(columns) or len(set(columns)) != len(columns):
                    raise ValueError('Unique FEN, Move, Result and GameId columns are required')
                if 'Split' in columns:
                    raise ValueError('Already partitioned input must not be split again')
                for number, row in enumerate(reader, 2):
                    try:
                        if None in row or any(v is None for v in row.values()):
                            raise ValueError('Malformed CSV row')
                        game, result = row['GameId'].strip(), row['Result'].strip()
                        if not game or result not in RESULTS:
                            raise ValueError('Missing GameId or invalid Result')
                        board = chess.Board(row['FEN'])
                        if not board.is_valid(): raise ValueError('Invalid board')
                        try: move = board.parse_uci(row['Move'].strip())
                        except ValueError: move = board.parse_san(row['Move'].strip())
                        if move not in board.legal_moves or move.uci() not in legal_mapping:
                            raise ValueError('Illegal or unmapped move')
                        split = assign_split(game, seed, validation_fraction, test_fraction)
                        existing = db.execute('SELECT result FROM games WHERE id=?', (game,)).fetchone()
                        if existing and existing[0] != result:
                            raise ValueError('Conflicting results for one GameId')
                        db.execute('INSERT OR IGNORE INTO games VALUES (?,?,?)', (game, result, split))
                        fen = board.fen()
                        position = ' '.join(fen.split()[:4])
                        db.execute('INSERT OR IGNORE INTO rows VALUES (?,?,?,?,?,?)',
                                   (fen, move.uci(), result, game, split, position))
                        input_rows += 1
                        if input_rows % 10000 == 0: db.commit()
                    except ValueError as error:
                        raise ValueError(f'Row {number}: {error}') from error
            after = source.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError('Input changed during preparation')
            # Training retains shared positions. Remove them from evaluation,
            # then remove validation positions from test. Game assignments never change.
            db.executescript('''
                CREATE TABLE selected AS
                SELECT fen, move, result, game, split, position FROM (
                    SELECT *, ROW_NUMBER() OVER (
                        PARTITION BY split, position, move, result ORDER BY game, fen
                    ) AS occurrence FROM rows
                ) WHERE occurrence=1;
                CREATE INDEX selected_positions ON selected(position, split);
                DELETE FROM selected WHERE split IN ('validation','test') AND position IN
                    (SELECT position FROM selected WHERE split='train');
                DELETE FROM selected WHERE split='test' AND position IN
                    (SELECT position FROM selected WHERE split='validation');
            ''')
            counts = {}
            for split in SPLITS:
                count = db.execute('SELECT COUNT(*) FROM selected WHERE split=?', (split,)).fetchone()[0]
                if not count: raise ValueError(f'{split} is empty after filtering; use more games or another explicit split configuration')
                counts[split] = {
                    'rows': count,
                    'games': db.execute('SELECT COUNT(DISTINCT game) FROM selected WHERE split=?', (split,)).fetchone()[0],
                    'assigned_games': db.execute('SELECT COUNT(*) FROM games WHERE split=?', (split,)).fetchone()[0],
                }
            overlaps = db.execute('SELECT COUNT(*) FROM (SELECT position FROM selected GROUP BY position HAVING COUNT(DISTINCT split)>1)').fetchone()[0]
            if overlaps: raise RuntimeError('Position overlap survived filtering')
            for name, selected in [('train', ('train',)), ('validation', ('validation',)),
                                   ('test', ('test',)), ('development', ('train', 'validation'))]:
                with (bundle / f'{name}.csv').open('w', newline='') as out:
                    writer = csv.writer(out)
                    writer.writerow(COLUMNS)
                    for split in selected:
                        writer.writerows(db.execute('SELECT fen, move, result, game, split FROM selected WHERE split=? ORDER BY game, fen, move, result', (split,)))
            manifest = {
                'schema_version': 1, 'source_sha256': source_hash,
                'mapping_sha256': hashlib.sha256(mapping_bytes).hexdigest(),
                'seed': seed, 'validation_fraction': validation_fraction, 'test_fraction': test_fraction,
                'split_algorithm': 'sha256(seed:GameId), first32bits; validation then test then train',
                'position_key': 'FEN board/turn/castling/legal-en-passant; clocks ignored',
                'overlap_policy': 'Keep train; purge train positions from validation/test; purge remaining validation positions from test',
                'deduplication': 'Same split/position/UCI move/result; choose smallest GameId then FEN',
                'input_rows': input_rows, 'retained_rows': sum(item['rows'] for item in counts.values()),
                'removed_rows': input_rows - sum(item['rows'] for item in counts.values()),
                'splits': counts, 'shared_positions': overlaps,
                'files': {p.name: sha256(p) for p in sorted(bundle.glob('*.csv'))},
                'limitations': 'Filtering changes evaluation distribution; held-out positions are not an Elo or tactical benchmark.',
            }
            atomic_json(bundle / 'manifest.json', manifest)
        os.rename(bundle, destination)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--mapping', type=Path, default=layout.MAPPING)
    parser.add_argument('--seed', type=int, default=1234)
    parser.add_argument('--validation-fraction', type=float, default=.1)
    parser.add_argument('--test-fraction', type=float, default=.1)
    args = parser.parse_args()
    result = prepare_dataset(args.csv, args.output_dir, args.mapping, args.seed, args.validation_fraction, args.test_fraction)
    print(json.dumps(result, indent=2))


if __name__ == '__main__': main()
