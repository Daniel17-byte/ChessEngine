"""Compare policy ranking on identical, precomputed Miguel logits."""
import argparse
import json
from pathlib import Path
import random
from statistics import median
import time

import chess
import torch

from core.chess_ai import ChessAI
from search import mcts_defense, tactical_kernels as kernels


class PreviousReview:
    """Keep earlier native kernels enabled when comparing the new batch scan."""
    def __init__(self, backend):
        self.backend = backend

    def __getattr__(self, name):
        if name in ('review_pool', 'scan_attacks', 'review_width'):
            raise AttributeError(name)
        return getattr(self.backend, name)


def review_benchmark(sample, rounds):
    native = kernels.backend
    if not hasattr(native, 'review_pool'):
        raise RuntimeError('Build and enable Rust tactics')
    modes = (PreviousReview(native), native)
    timings = [[], []]
    try:
        for step in range(rounds + 1):
            results = {}
            for mode in (step % 2, 1-step % 2):
                kernels.backend = modes[mode]
                output = []
                start = time.perf_counter()
                for b, ranked in sample:
                    stats = {}
                    pool = mcts_defense.tactical_pool(b, ranked, time.monotonic()+2, stats)
                    output.append((pool, stats))
                elapsed = time.perf_counter() - start
                results[mode] = output
                if step:
                    timings[mode].append(elapsed)
            for (board, _), old, new in zip(sample, results[0], results[1]):
                if old != new:
                    raise AssertionError((board.fen(), old, new))
    finally:
        kernels.backend = native
    old, new = map(median, timings)
    print(f'MCTS review identical candidates and stats, previous {old:.5f}s Rust {new:.5f}s '
          f'speedup {old/new:.2f}x')



def positions(count):
    fens = json.loads(Path(__file__).with_name('middle1000.json').read_text())
    return [chess.Board(fen) for fen in random.Random(1703).sample(fens, count)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--positions', type=int, default=1000)
    parser.add_argument('--rounds', type=int, default=5)
    parser.add_argument('--top-n', type=int, default=5)
    parser.add_argument('--review', action='store_true', help='Also compare tactical shortlists')
    args = parser.parse_args()
    if not 1 <= args.positions <= 1000 or min(args.rounds, args.top_n) < 1:
        parser.error('Invalid counts')
    torch.set_num_threads(8)
    bot = ChessAI(default_strategy='model', shared_inference=True)
    if not hasattr(getattr(bot.mcts.rust, 'Policy', None), 'rank'):
        parser.error('Rebuild and enable Rust policy')
    boards = positions(args.positions)
    sample = [(b, bot._predict_policy(b, {})) for b in boards]
    times = [[], []]
    for step in range(args.rounds + 1):
        results = {}
        for mode in (step % 2, 1-step % 2):
            bot.mcts.compact_policy = bool(mode)
            start = time.perf_counter()
            results[mode] = [bot._top_legal_model_moves(b, row, args.top_n) for b, row in sample]
            elapsed = time.perf_counter() - start
            if step:
                times[mode].append(elapsed)
        for (board, _), old, new in zip(sample, results[0], results[1]):
            if old != new:
                raise AssertionError((board.fen(), old, new))
    bot.mcts.compact_policy = True
    direct = sum(bot._native_ranking(b, row, args.top_n, {}, bot._board_cache_key(b)) is not None
                 for b, row in sample)
    old, new = map(median, times)
    print(f'{bot.model_id} {bot.device} identical legal lists and top {args.top_n} on {len(sample)} '
          f'positions, {direct} direct Rust rankings')
    print(f'Previous {old:.5f}s Rust {new:.5f}s speedup {old/new:.2f}x, inference excluded')
    if args.review:
        review_benchmark([(b, bot._top_legal_model_moves(b, row, 256)[1])
                          for b, row in sample], args.rounds)


if __name__ == '__main__':
    main()
