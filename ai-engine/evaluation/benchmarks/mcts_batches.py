"""Paired, cold-cache MCTS throughput and Stockfish move agreement."""
import argparse
from collections import Counter
import csv
import os
import random
from statistics import median
import time

import chess
import torch

from config import paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', choices=['mps', 'cpu', 'cuda'], default='cpu')
    parser.add_argument('--threads', type=int, default=8)
    parser.add_argument('--positions', type=int, default=32)
    parser.add_argument('--simulations', type=int, default=2048)
    parser.add_argument('--seconds', type=float, default=0, help='0 uses only a visit limit')
    parser.add_argument('--cap', type=int, default=128)
    parser.add_argument('--seed', type=int, default=1703)
    parser.add_argument('--reference', type=str, default=str(
        paths.OUTPUTS/'benchmarks/miguel_agreement_games/stockfish.csv'))
    args = parser.parse_args()
    if min(args.threads, args.positions, args.simulations, args.cap) < 1 or args.seconds < 0 or args.cap > 128:
        parser.error('Use positive counts, cap <= 128 and nonnegative seconds')
    with open(args.reference) as f:
        rows = random.Random(args.seed).sample(list(csv.DictReader(f)), args.positions)
    os.environ['CHESS_INFERENCE_DEVICE'] = args.device
    from core.chess_ai import ChessAI
    torch.set_num_threads(args.threads)
    m = ChessAI(default_strategy='mcts', shared_inference=True).mcts
    m.draw_on_threefold = m.full_search = True
    stats = {False: [], True: []}
    sizes = Counter()
    for i, row in enumerate([rows[0], *rows]):
        board = chess.Board(row['fen'])
        for dynamic in (bool(i % 2), not bool(i % 2)):
            m.reset_tree()
            m.clear_cache()
            m.batch_size = args.cap if dynamic else 32
            m.dynamic_batches = dynamic
            start = time.monotonic()
            deadline = start + args.seconds if args.seconds else float('inf')
            root = m._acquire_root(board)
            visits = m._run_simulations(root, board, args.simulations, deadline, competitive=True)
            end = time.monotonic()
            move = root.best_move_by_visits().uci() if visits else None
            if i:
                stats[dynamic].append((visits, end-start, move, move == row['stockfish'], max(0., end-deadline)))
                sizes.update(m.last_batch_sizes)
    for dynamic, results in stats.items():
        visits, times, moves, hits, late = zip(*results)
        print('adaptive' if dynamic else 'fixed', 'visits', sum(visits),
              'sims/s', round(sum(visits)/sum(times)), 'median ms', round(1000*median(times), 2),
              'stockfish', sum(hits), '/', len(rows), 'overruns', sum(t > 0 for t in late),
              'max late ms', round(max(late)*1000, 2))
    print('same move', sum(a[2] == b[2] for a, b in zip(*stats.values())), '/', len(rows),
          'adaptive visits per batch', sizes.most_common(10))


if __name__ == '__main__':
    main()
