"""Paired timed comparison of final tactical checks, excluding model inference."""
import argparse
import json
from pathlib import Path
import random
from statistics import median
import time

import chess

from search import tactical_kernels as kernels
from search.repetition import tactical_choice


class Legacy:
    def __init__(self, backend):
        self.backend = backend

    def __getattr__(self, name):
        if name in ('checking_line', 'prove_attack', 'queen_choice', 'tactical_choice'):
            raise AttributeError(name)
        return getattr(self.backend, name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--positions', type=int, default=128)
    parser.add_argument('--rounds', type=int, default=3)
    args = parser.parse_args()
    fens = json.loads(Path(__file__).with_name('middle1000.json').read_text())
    if not 1 <= args.positions <= len(fens) or args.rounds < 1:
        parser.error('Invalid counts')
    native = kernels.backend
    if not hasattr(native, 'queen_choice'):
        parser.error('Rebuild and enable Rust tactics')
    rng = random.Random(1703)
    sample = []
    for fen in rng.sample(fens, args.positions):
        board = chess.Board(fen)
        moves = list(board.legal_moves)
        rng.shuffle(moves)
        sample.append((board, moves))
    modes = (Legacy(native), native)
    timings = [[], []]
    different = set()
    changed = [0, 0]
    try:
        for iteration in range(args.rounds):
            total = [0., 0.]
            for i, (board, moves) in enumerate(sample):
                results = [None, None]
                first = (i + iteration) % 2
                for mode in (first, 1-first):
                    kernels.backend = modes[mode]
                    start = time.perf_counter()
                    choice = tactical_choice(board, moves[0], lambda: moves)
                    total[mode] += time.perf_counter() - start
                    if choice not in moves or board.move_stack:
                        raise RuntimeError('Invalid move or altered board')
                    changed[mode] += choice != moves[0]
                    results[mode] = choice
                if results[0] != results[1]:
                    different.add(i)
            for mode in (0, 1):
                timings[mode].append(total[mode])
    finally:
        kernels.backend = native
    old, new = map(median, timings)
    print(f'{len(sample)} positions, {args.rounds} rounds, randomized legal ranking')
    print(f'Previous {old:.4f}s Rust {new:.4f}s speedup {old/new:.2f}x')
    print(f'Overrides {changed}, positions with differing choices {len(different)}')
    for index in sorted(different)[:5]:
        board, moves = sample[index]
        print(index, board.fen(), moves[0].uci())


if __name__ == '__main__':
    main()
