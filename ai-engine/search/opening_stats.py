"""Build bounded book adjustments offline from a single model's rated games."""
import argparse
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import chess.pgn
from config.paths import RESOURCES

PROFILE = RESOURCES / 'books' / 'opening_results.json'


def opponent_key(name):
    return hashlib.sha256(name.casefold().encode()).hexdigest()[:16]


def build(stream, account):
    seen = set()
    rows = defaultdict(list)
    while game := chess.pgn.read_game(stream):
        h = game.headers
        gid = h.get('GameId')
        if (game.errors or not gid or gid in seen or not h['Event'].startswith('rated ')
                or game.board().fen() != chess.STARTING_FEN):
            continue
        white = h['White'].casefold() == account.casefold()
        if not white and h['Black'].casefold() != account.casefold():
            continue
        side = 'Black' if white else 'White'
        try:
            diff = int(h[side+'Elo']) - int(h['WhiteElo' if white else 'BlackElo'])
            score = {'1-0': 1, '0-1': 0, '1/2-1/2': .5}[h['Result']]
        except (ValueError, KeyError):
            continue
        seen.add(gid)
        delta = (score if white else 1-score) - 1/(1+10**(max(-800, min(800, diff))/400))
        prefix = []
        for i, move in enumerate(game.mainline_moves()):
            if i >= 16:
                break
            prefix.append(move.uci())
            if (i % 2 == 0) == white:
                for key in ('*', opponent_key(h[side])):
                    rows[key, ' '.join(prefix)].append(delta)
    profile = {}
    for (key, line), values in rows.items():
        if len(values) >= (3 if key == '*' else 2):
            profile.setdefault(key, {})[line] = round(2*sum(values)/(6+len(values)), 4)
    return profile


@lru_cache(maxsize=1)
def profiles():
    try:
        return json.loads(PROFILE.read_text())
    except (OSError, ValueError):
        return {}


def multiplier(model, opponent, line):
    try:
        data = profiles().get(model, {})
        offset = data.get('*', {}).get(line, 0)
        if isinstance(opponent, str):
            offset += data.get(opponent_key(opponent), {}).get(line, 0)
        return min(1.6, max(.6, 1 + offset))
    except (AttributeError, TypeError):
        return 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pgn', type=Path)
    parser.add_argument('--account', required=True)
    parser.add_argument('--model', required=True)
    args = parser.parse_args()
    with args.pgn.open(encoding='utf8') as stream:
        result = build(stream, args.account)
    if not result:
        parser.error('No qualifying repeated lines')
    data = profiles()
    data[args.model] = result
    PROFILE.parent.mkdir(parents=True, exist_ok=True)
    PROFILE.write_text(json.dumps(data, indent=2, sort_keys=True)+'\n')
    print(PROFILE, len(result.get('*', {})), 'lines')
