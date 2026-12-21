"""Paired alpha-beta comparison with identical tactical kernels and candidates."""
import argparse
from collections import Counter
import json
from pathlib import Path
import random
from statistics import median
import time

import chess

from search.alpha_beta import Search
from fastgame.tactics import balance


def run(board, depth, width, native):
    turn = board.turn
    def candidates(b, _):
        legal = list(b.legal_moves)
        return legal if b.is_check() else legal[:width]

    def evaluate(b):
        return balance(b) / (1000 if b.turn == turn else -1000)

    search = Search(board, candidates, evaluate)
    search.native = native
    start = time.perf_counter()
    score = None
    iterations = []
    for d in range(1, depth+1):
        score, move = search.iteration(d, score)
        if native and not search.last_native:
            raise RuntimeError('Rust alpha-beta unavailable')
        iterations.append((score, move, search.root_scores.copy()))
    duration = time.perf_counter() - start
    return duration, iterations, search.stats


def model_comparison(sample, args):
    import os
    from unittest.mock import patch
    import torch
    from core.chess_ai import ChessAI
    from search.native_search import rust
    if not hasattr(rust, 'alpha_beta'):
        raise RuntimeError('Rebuild Rust first')
    torch.set_num_threads(8)
    bot = ChessAI(default_strategy="model", shared_inference=True)
    timings = [[], []]
    for r in range(args.rounds):
        totals = [0., 0.]
        nodes = 0
        for i, fen in enumerate([sample[0], *sample]):
            board = chess.Board(fen)
            pair = {}
            for mode in ((i+r) % 2, 1-(i+r) % 2):
                bot._recent_predictions.clear()
                with patch.dict(os.environ, CHESS_RUST_ALPHA=str(mode)):
                    start = time.perf_counter()
                    move = bot.get_best_move_from_model(board, top_n=args.width, depth=args.depth)
                    elapsed = time.perf_counter() - start
                if i:
                    totals[mode] += elapsed
                pair[mode] = move, list(bot.last_iterations), dict(bot.last_search)
                if board.move_stack or board.fen() != chess.Board(fen).fen():
                    raise RuntimeError('Board changed')
            if pair[0] != pair[1]:
                raise RuntimeError(f'Model mismatch {fen}: {pair}')
            if i:
                nodes += bot.last_search.get('nodes', 0)
        if not nodes:
            raise RuntimeError('No alpha-beta nodes visited')
        for mode, seconds in enumerate(totals):
            timings[mode].append(seconds)
    old, new = map(median, timings)
    print(bot.model_id, bot.device, len(sample), 'positions', nodes, 'nodes')
    print(f'Python {old:.3f}s Rust {new:.3f}s speedup {old/new:.3f}x, identical moves and iterations')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--positions', type=int, default=128)
    parser.add_argument('--depth', type=int, default=5)
    parser.add_argument('--width', type=int, default=3)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--model', action='store_true', help='Include full local model inference')
    args = parser.parse_args()
    fens = json.loads(Path(__file__).with_name('middle1000.json').read_text())
    if min(args.positions, args.depth, args.width, args.rounds) < 1 or args.positions > len(fens):
        parser.error('Invalid counts')
    sample = random.Random(1703).sample(fens, args.positions)
    if args.model:
        return model_comparison(sample, args)
    timings = [[], []]
    for r in range(args.rounds):
        totals = [0., 0.]
        stats = Counter()
        for i, fen in enumerate(sample):
            board = chess.Board(fen)
            pair = {}
            for native in ((i+r) % 2, 1-(i+r) % 2):
                seconds, results, counts = run(board, args.depth, args.width, bool(native))
                totals[native] += seconds
                pair[native] = results, counts
                if board.move_stack or board.fen() != chess.Board(fen).fen():
                    raise RuntimeError('Board changed')
            if pair[0] != pair[1]:
                raise RuntimeError(f'Alpha-beta mismatch {fen}: {pair}')
            stats.update(counts)
        for mode, seconds in enumerate(totals):
            timings[mode].append(seconds)
    old, new = map(median, timings)
    print(f'{len(sample)} positions, depth {args.depth}, width {args.width}, {args.rounds} rounds')
    print(f'Python {old:.3f}s Rust {new:.3f}s speedup {old/new:.3f}x')
    print('Identical iterations, root scores and counters', dict(stats))


if __name__ == '__main__':
    main()
