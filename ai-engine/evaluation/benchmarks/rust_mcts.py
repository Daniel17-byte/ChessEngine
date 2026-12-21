"""Compare fixed-work MCTS with and without Rust. No training or network calls."""
import argparse
import gc
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter

import chess
import numpy as np
import torch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--simulations', type=int, default=256)
    parser.add_argument('--rounds', type=int, default=4)
    parser.add_argument('--threads', type=int, default=2)
    args = parser.parse_args()
    if min(vars(args).values()) < 1:
        parser.error('Positive counts required')
    os.environ['CHESS_INFERENCE_DEVICE'] = 'cpu'
    from core.chess_ai import ChessAI
    from search.native_search import rust
    if rust is None:
        parser.error('Build the Rust module first and enable native search')
    torch.set_num_threads(args.threads)
    engine = ChessAI(default_strategy='mcts', shared_inference=True).mcts
    fens = json.loads(Path(__file__).with_name('middle1000.json').read_text())
    boards = [chess.Board(), *(chess.Board(fen) for fen in fens[:3])]
    for competitive in (False, True):
        engine.draw_on_threefold = competitive
        engine.batch_size = 32 if competitive else 16
        timings = {False: [], True: []}
        for iteration in range(-1, args.rounds):
            reference = []
            for enabled in ([False, True] if iteration % 2 == 0 else [True, False]):
                engine.rust = rust if enabled else None
                duration = 0.
                results = []
                gc.collect()
                for index, board in enumerate(boards):
                    engine.clear_cache()
                    engine.reset_tree()
                    np.random.seed(42 + index)
                    start = perf_counter()
                    root = engine._acquire_root(board, add_noise=not competitive)
                    engine._run_simulations(root, board, args.simulations, competitive=competitive)
                    duration += perf_counter() - start
                    results.append((root.total_value, [(c.move, c.visit_count, c.total_value) for c in root.children]))
                if reference and reference != results:
                    raise RuntimeError('MCTS root visits or values differ')
                reference = results
                if iteration >= 0:
                    timings[enabled].append(duration)
        old, new = (median(times) for times in timings.values())
        print('competitive' if competitive else 'self-play', 'positions', len(boards),
              'baseline sims/s', round(args.simulations*len(boards)/old, 1),
              'Rust sims/s', round(args.simulations*len(boards)/new, 1),
              'speedup', round(old/new, 4), 'identical root results', flush=True)


if __name__ == '__main__':
    main()
