"""Build the fixed, color-balanced regression suite from local CSVs."""
import csv
import json
from pathlib import Path
import chess

SUITE = Path(__file__).with_name('search_500.json')
GROUPS = ('opening', 'positional', 'tactics', 'defense', 'endgame')


def build():
    buckets = {(g, c): [] for g in GROUPS for c in chess.COLORS}
    seen, games = set(), set()

    def add(group, b, game, solution=None):
        bucket = buckets[group, b.turn]
        key = b._transposition_key()
        if len(bucket) == 50 or key in seen or game in games:
            return
        if not b.is_valid() or b.is_game_over() or b.legal_moves.count() < 2:
            return
        bucket.append(dict(category=group, fen=b.fen(), source=game, solution=solution))
        seen.add(key)
        games.add(game)

    with open('data/labeled/ultron_81m_shuffled.csv', newline='') as f:
        for row in csv.DictReader(f):
            if row['GameId'].startswith('puz_') or not row['sf_cp'] or abs(float(row['sf_cp'])) > 65:
                continue
            b = chess.Board(row['FEN'])
            if b.is_check():
                continue
            if 5 <= b.fullmove_number <= 10 and b.occupied.bit_count() >= 28:
                add('opening', b, row['GameId'])
            elif (15 <= b.fullmove_number <= 35 and b.occupied.bit_count() >= 17
                  and not any(b.generate_legal_captures())):
                add('positional', b, row['GameId'])
            elif 6 <= b.occupied.bit_count() <= 10:
                add('endgame', b, row['GameId'])
            if all(len(buckets[g,c]) == 50 for g in ('opening','positional','endgame') for c in chess.COLORS):
                break

    with open('data/puzzles/lichess_db_puzzle.csv', newline='') as f:
        for row in csv.DictReader(f):
            if not 1400 <= int(row['Rating']) <= 2400 or int(row['Popularity']) < 85:
                continue
            themes = row['Themes'].split()
            if 'defensiveMove' in themes:
                group = 'defense'
            elif 'middlegame' in themes and 'mateIn1' not in themes:
                group = 'tactics'
            else:
                continue
            b = chess.Board(row['FEN'])
            setup, answer, *_ = row['Moves'].split()
            b.push_uci(setup)
            b.parse_uci(answer)
            add(group, b, row['GameUrl'].split('#')[0].removesuffix('/black'), answer)
            if all(len(v) == 50 for v in buckets.values()):
                break
    if not all(len(v) == 50 for v in buckets.values()):
        raise ValueError({k:len(v) for k,v in buckets.items()})
    return [buckets[g,c][i] for i in range(50) for c in chess.COLORS for g in GROUPS]


if __name__ == '__main__':
    SUITE.write_text(json.dumps(build(), indent=2) + '\n')
