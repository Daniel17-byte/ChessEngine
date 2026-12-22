"""Paired warm-cache Syzygy root and leaf checks with real local files."""
import argparse
import random
from statistics import median
import time

import chess

from search import endgames
from search.tactical_kernels import key, reversible_keys


def sample(count):
    rng = random.Random(5401)
    groups = ('KQk', 'KRk', 'KPk', 'KPPk', 'KQkr', 'KRkp', 'KRPkp', 'KQkqp')
    for i in range(count):
        pieces = groups[i % len(groups)]
        while True:
            b = chess.Board(None)
            b.turn = rng.choice(chess.COLORS)
            for name, sq in zip(pieces, rng.sample(range(64), len(pieces))):
                b.set_piece_at(sq, chess.Piece.from_symbol(name))
            b.halfmove_clock = rng.choice((0, 1, 20, 79, 95, 98, 99))
            if b.is_valid() and not b.is_game_over():
                yield b
                break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--positions', type=int, default=128)
    parser.add_argument('--rounds', type=int, default=3)
    args = parser.parse_args()
    if min(args.positions, args.rounds) < 1:
        parser.error('Expected positive counts')
    tb = endgames.tables()
    native = endgames.native_tables(endgames.table_value)
    if native is None:
        parser.error('Build Rust Syzygy and configure local tables')
    boards = list(sample(args.positions))
    print('Indexed files', native.files)
    try:
        # Exercise the actual Python wrappers, including board conversion.
        for probe in (endgames.table_value, endgames.table_move):
            samples = [[], []]
            for r in range(args.rounds+1):
                results = {}
                for mode in (r % 2, 1-r % 2):
                    tb.native = native if mode else None
                    start = time.perf_counter()
                    results[mode] = [probe(b) for b in boards]
                    if r:
                        samples[mode].append(time.perf_counter()-start)
                for b, old, new in zip(boards, results[0], results[1]):
                    if old != new:
                        raise AssertionError((b.fen(), old, new))
            old, new = map(median, samples)
            if probe is endgames.table_move:
                direct = sum(native.root(reversible_keys(b), b.halfmove_clock, None) is not None
                             for b in boards)
            else:
                direct = sum(native.value(key(b), b.halfmove_clock) is not None for b in boards)
            print(f'{probe.__name__} direct {direct}/{len(boards)}, Python {old:.5f}s '
                  f'Rust {new:.5f}s speedup {old/new:.2f}x')
    finally:
        tb.native = native


if __name__ == '__main__':
    main()
