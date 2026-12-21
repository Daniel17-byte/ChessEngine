"""Paired tactical kernel timings on reproducible standard positions."""
import argparse
import json
from pathlib import Path
import random
from statistics import median
import time

import chess

from search import tactical_kernels as kernels
from search.attack_patterns import patterns, snapshot
from search.mate_search import forced_mate
from search.mcts_defense import fork_gain


def sample(board, moves):
    before = snapshot(board)
    labels = []
    forks = []
    for move in moves:
        captured = board.piece_type_at(move.to_square)
        board.push(move)
        try:
            labels.append(patterns(board, move, before, captured))
            targets = board.attacks_mask(move.to_square) & board.occupied_co[board.turn] & ~board.pawns
            if targets.bit_count() >= 2:
                forks.append(fork_gain(board, move.to_square, targets, float('inf')))
        finally:
            board.pop()
    return labels, forks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--positions', type=int, default=64)
    parser.add_argument('--rounds', type=int, default=3)
    args = parser.parse_args()
    native = kernels.backend
    fens = json.loads(Path(__file__).with_name('middle1000.json').read_text())
    if not native or not 1 <= args.positions <= len(fens) or args.rounds < 1:
        parser.error('Build the Rust module, enable tactics and supply valid counts')
    boards = [chess.Board(fen) for fen in random.Random(1703).sample(fens, args.positions)]
    cases = [(board, list(board.legal_moves)) for board in boards]
    tasks = {
        'SEE': lambda b, moves: [kernels.see(b, m) for m in moves if b.is_capture(m)],
        'ordering': kernels.ordered,
        'quiescence 4': lambda b, _: kernels.quiet(b, depth=4),
        'motifs + forks': sample,
        'mate 3 plies': lambda b, _: forced_mate(b, 3),
    }
    try:
        for name, run in tasks.items():
            timings = [[], []]
            for i in range(args.rounds):
                results = {}
                for mode in (i % 2, 1 - i % 2):
                    kernels.backend = native if mode else None
                    start = time.perf_counter()
                    results[mode] = [run(b, moves) for b, moves in cases]
                    timings[mode].append(time.perf_counter() - start)
                for (b, _), old, new in zip(cases, results[0], results[1]):
                    if old != new or b.move_stack:
                        raise RuntimeError(f'{name} mismatch {b.fen()} {old} vs {new}')
            old, new = map(median, timings)
            print(f'{name}: {old*1000:.2f} -> {new*1000:.2f} ms, {old/new:.2f}x, identical', flush=True)
    finally:
        kernels.backend = native


if __name__ == '__main__':
    main()
