"""Read-only streaming CSV audit; SQLite bounds RAM used by duplicate detection."""
from config import paths as layout
import argparse
import csv
import hashlib
import json
import math
import sqlite3
import tempfile
from pathlib import Path

import chess
from datasets.preparation.dataset_split import game_is_validation
from runtime.job_supervisor import atomic_json

RESULTS = {'1-0', '0-1', '1/2-1/2'}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def audit_dataset(path, mapping_path, seed=1234, val_fraction=.01, max_rows=None, move_format='auto'):
    path, mapping_path = Path(path), Path(mapping_path)
    if not math.isfinite(val_fraction) or not 0 < val_fraction < 1:
        raise ValueError('val_fraction must be between 0 and 1')
    if max_rows is not None and max_rows < 1:
        raise ValueError('max_rows must be positive')
    mapping_bytes = mapping_path.read_bytes()
    mapping = json.loads(mapping_bytes)
    if not isinstance(mapping, (list, dict)):
        raise ValueError('Move mapping must be a list or object')
    moves = set(mapping)
    before = path.stat()
    source_hash = sha256(path)
    counts = dict(rows=0, policy_usable=0, value_usable=0, invalid_fen=0,
                  invalid_move=0, unmapped_move=0, invalid_result=0, empty_game_id=0,
                  malformed_row=0)
    split_rows = {'train': 0, 'validation': 0, 'unknown': 0}
    examples = []
    truncated = False
    with tempfile.TemporaryDirectory(prefix='chess-audit-') as temporary:
        with sqlite3.connect(str(Path(temporary) / 'audit.sqlite')) as db:
            db.executescript('''
                CREATE TABLE positions (position TEXT PRIMARY KEY, mask INTEGER, n INTEGER);
                CREATE TABLE examples (position TEXT, move TEXT, result TEXT, n INTEGER,
                                       PRIMARY KEY(position, move, result));
                CREATE TABLE games (id TEXT, result TEXT, PRIMARY KEY(id, result));
            ''')
            with path.open(newline='', encoding='utf-8-sig') as source:
                reader = csv.DictReader(source)
                columns = reader.fieldnames or []
                if not {'FEN', 'Move'} <= set(columns):
                    raise ValueError('CSV requires FEN and Move columns')
                if len(columns) != len(set(columns)):
                    raise ValueError('Duplicate CSV column names')
                if 'Split' in columns:
                    split_rows['test'] = 0
                    if 'GameId' not in columns:
                        raise ValueError('Prepared splits require GameId')
                def issue(kind, row_number):
                    counts[kind] += 1
                    if len(examples) < 20:
                        examples.append({'row': row_number, 'issue': kind})
                for row in reader:
                    if max_rows is not None and counts['rows'] >= max_rows:
                        truncated = True
                        break
                    counts['rows'] += 1
                    number = counts['rows'] + 1
                    if None in row or any(value is None for value in row.values()):
                        issue('malformed_row', number)
                        continue
                    result = row.get('Result', '').strip()
                    game = row.get('GameId', '').strip()
                    if 'Result' in columns and result not in RESULTS:
                        issue('invalid_result', number)
                    if 'GameId' in columns and not game:
                        issue('empty_game_id', number)
                    if game and result in RESULTS:
                        db.execute('INSERT OR IGNORE INTO games VALUES (?, ?)', (game, result))
                    try:
                        board = chess.Board(row['FEN'].strip())
                        if not board.is_valid():
                            raise ValueError('Illegal board state')
                    except ValueError:
                        issue('invalid_fen', number)
                        continue
                    text = row['Move'].strip()
                    try:
                        move = None
                        if move_format in ('uci', 'auto'):
                            try: move = board.parse_uci(text)
                            except ValueError:
                                if move_format == 'uci': raise
                        if move is None:
                            move = board.parse_san(text)
                        if move not in board.legal_moves:
                            raise ValueError('Illegal move')
                    except ValueError:
                        issue('invalid_move', number)
                        continue
                    if move.uci() not in moves:
                        issue('unmapped_move', number)
                        continue
                    counts['policy_usable'] += 1
                    if result in RESULTS:
                        counts['value_usable'] += 1
                    split = ('validation' if game_is_validation(game, seed, val_fraction) else 'train') if game else 'unknown'
                    if 'Split' in columns:
                        split = row['Split'].strip()
                        if split not in ('train', 'validation', 'test'):
                            raise ValueError(f'Invalid prepared Split at row {number}')
                    # Result-bearing CSV training skips unknown results entirely.
                    eligible = 'Result' not in columns or result in RESULTS
                    if eligible:
                        split_rows[split] += 1
                    # Normalize clocks away but retain turn, castling and legal EP.
                    position = ' '.join(board.fen().split()[:4])
                    mask = {'train': 1, 'validation': 2, 'test': 4}.get(split, 0) if eligible else 0
                    db.execute('INSERT INTO positions VALUES (?, ?, 1) ON CONFLICT(position) '
                               'DO UPDATE SET mask=mask|excluded.mask, n=n+1', (position, mask))
                    db.execute('INSERT INTO examples VALUES (?, ?, ?, 1) ON CONFLICT(position, move, result) '
                               'DO UPDATE SET n=n+1', (position, move.uci(), result))
                    if counts['rows'] % 10000 == 0:
                        db.commit()
            scalar = lambda query: db.execute(query).fetchone()[0]
            duplicates = {
                'unique_positions': scalar('SELECT COUNT(*) FROM positions'),
                'repeated_position_rows': scalar('SELECT COALESCE(SUM(n-1),0) FROM positions'),
                'repeated_example_rows': scalar('SELECT COALESCE(SUM(n-1),0) FROM examples'),
                'train_validation_shared_positions': scalar('SELECT COUNT(*) FROM positions WHERE mask&3=3'),
                'test_development_shared_positions': scalar('SELECT COUNT(*) FROM positions WHERE mask&4=4 AND mask&3>0'),
                'games_with_conflicting_results': scalar('SELECT COUNT(*) FROM (SELECT id FROM games GROUP BY id HAVING COUNT(*)>1)'),
            }
            games = scalar('SELECT COUNT(DISTINCT id) FROM games')
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError('Dataset changed during audit; run again on a stable file')
    warnings = []
    if truncated: warnings.append('Partial scan: counts describe the prefix only, not the whole dataset.')
    if 'GameId' not in columns: warnings.append('No GameId: reliable game split cannot be audited; regenerate from PGN.')
    if 'Result' not in columns: warnings.append('No Result: this dataset cannot train the value head from game outcomes.')
    if duplicates['train_validation_shared_positions']:
        warnings.append('Positions occur in both splits. Shared openings are common; review before claiming independent validation.')
    if duplicates['test_development_shared_positions']:
        warnings.append('Test positions overlap development data; this is not an isolated holdout.')
    if duplicates['games_with_conflicting_results']: warnings.append('Some GameIds have contradictory results.')
    if not split_rows['train'] or not split_rows['validation']: warnings.append('The audited rows do not provide both train and validation examples.')
    return {'schema_version': 1, 'dataset': str(path.resolve()), 'sha256': source_hash,
            'mapping_sha256': hashlib.sha256(mapping_bytes).hexdigest(), 'bytes': before.st_size,
            'complete_scan': not truncated, 'max_rows': max_rows, 'columns': columns,
            'seed': seed, 'val_fraction': val_fraction, 'move_format': move_format,
            'split_source': 'Split column' if 'Split' in columns else 'GameId hash' if 'GameId' in columns else 'unknown',
            'counts': counts, 'games_with_valid_result': games,
            'eligible_split_rows': split_rows, 'duplicates': duplicates,
            'issue_examples': examples, 'warnings': warnings,
            'position_key': 'FEN board/turn/castling/legal-en-passant; clocks ignored',
            'independent_test_set': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    parser.add_argument('--mapping', type=Path, default=layout.MAPPING)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seed', type=int, default=1234)
    parser.add_argument('--val-fraction', type=float, default=.01)
    parser.add_argument('--max-rows', type=int)
    parser.add_argument('--move-format', choices=['auto', 'uci', 'san'], default='auto')
    args = parser.parse_args()
    if args.output.resolve() in (args.csv.resolve(), args.mapping.resolve()):
        parser.error('Report must not overwrite the dataset or move mapping')
    report = audit_dataset(args.csv, args.mapping, args.seed, args.val_fraction, args.max_rows, args.move_format)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(args.output, report)
    print(json.dumps({'report': str(args.output), 'complete_scan': report['complete_scan'],
                      'counts': report['counts'], 'warnings': report['warnings']}, indent=2))


if __name__ == '__main__':
    main()
