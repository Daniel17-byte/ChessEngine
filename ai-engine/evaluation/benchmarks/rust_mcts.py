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


@torch.inference_mode()
def profile(engine, boards, rounds):
    from search.mcts import HAS_CYTHON_BATCH, cy_encode_board_batch
    for size in (16, 32):
        batch = boards[:size]
        samples = []
        for iteration in range(-2, rounds):
            start = perf_counter()
            if HAS_CYTHON_BATCH and cy_encode_board_batch is not None:
                arr = cy_encode_board_batch(batch)
            else:
                arr = np.stack([engine.encode_fn(board) for board in batch])
            encoded = perf_counter()
            policy, value = engine.model(torch.from_numpy(arr).to(engine.device))
            value.cpu()
            policy.cpu()
            inferred = perf_counter()
            engine._legal_batch(batch)
            end = perf_counter()
            if iteration >= 0:
                samples.append((encoded-start, inferred-encoded, end-inferred))
        print('batch', size, 'encode / inference with transfers / legal moves (ms)',
              [round(1000 * median(t), 3) for t in zip(*samples)], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--simulations', type=int, default=256)
    parser.add_argument('--rounds', type=int, default=4)
    parser.add_argument('--threads', type=int, default=2)
    parser.add_argument('--device', choices=('cpu', 'mps', 'cuda'), default='cpu')
    parser.add_argument('--profile', action='store_true', help='Time inference stages separately and exit')
    parser.add_argument('--tree', action='store_true', help='Include native Rust nodes with Rust rollouts')
    parser.add_argument('--overlap-only', action='store_true', help='Compare Metal scheduling only')
    parser.add_argument('--rollouts-only', action='store_true',
                        help='Keep Rust move generation enabled on both sides')
    parser.add_argument('--warm-cache', action='store_true',
                        help='Precompute predictions and require zero misses while timing')
    args = parser.parse_args()
    if min(args.rounds, args.simulations, args.threads) < 1:
        parser.error('Positive counts required')
    if args.overlap_only and (args.device != 'mps' or args.warm_cache or args.rollouts_only or args.tree):
        parser.error('Metal comparisons require MPS, cold cache and no --rollouts-only')
    os.environ['CHESS_INFERENCE_DEVICE'] = args.device
    from core.chess_ai import ChessAI
    from search.native_search import rust
    if not hasattr(rust, 'Rollouts'):
        parser.error('Build the Rust module first and enable native search')
    if args.tree and not hasattr(rust, 'Node'):
        parser.error('Rebuild the Rust extension to include tree support')
    torch.set_num_threads(args.threads)
    engine = ChessAI(default_strategy='mcts', shared_inference=True).mcts
    fens = json.loads(Path(__file__).with_name('middle1000.json').read_text())
    if args.profile:
        return profile(engine, [chess.Board(fen) for fen in fens[:32]], args.rounds)
    boards = [chess.Board(), *(chess.Board(fen) for fen in fens[:3])]
    for competitive in (False, True):
        engine.draw_on_threefold = competitive
        engine.batch_size = 32 if competitive else 16
        engine.clear_cache()
        if args.warm_cache:
            # Immediate cache hits update visits before the next selection, so
            # warm searches can reach different leaves than cold batches.
            engine.rust = rust
            engine.rust_rollouts = False
            for index, board in enumerate(boards):
                for _ in range(32):
                    misses = engine.cache_misses
                    engine.reset_tree()
                    np.random.seed(42 + index)
                    root = engine._acquire_root(board, add_noise=not competitive)
                    engine._run_simulations(root, board, args.simulations, competitive=competitive)
                    if engine.cache_misses == misses:
                        break
                else:
                    raise RuntimeError('Cache did not stabilize')
        timings = {False: [], True: []}
        for iteration in range(-1, args.rounds):
            reference = []
            for enabled in ([False, True] if iteration % 2 == 0 else [True, False]):
                engine.rust = rust if enabled or args.rollouts_only or args.overlap_only else None
                engine.rust_rollouts = enabled and not args.overlap_only
                engine.rust_tree = args.tree and enabled
                if args.overlap_only:
                    engine.overlap_mps = enabled
                duration = 0.
                results = []
                gc.collect()
                for index, board in enumerate(boards):
                    if not args.warm_cache:
                        engine.clear_cache()
                    misses = engine.cache_misses
                    engine.reset_tree()
                    np.random.seed(42 + index)
                    start = perf_counter()
                    root = engine._acquire_root(board, add_noise=not competitive)
                    engine._run_simulations(root, board, args.simulations, competitive=competitive)
                    duration += perf_counter() - start
                    if args.warm_cache and iteration >= 0 and engine.cache_misses != misses:
                        raise RuntimeError('Cache miss during warm benchmark')
                    results.append((root.total_value, [(c.move, c.visit_count, c.total_value) for c in root.children]))
                if reference and reference != results:
                    raise RuntimeError('MCTS root visits or values differ')
                reference = results
                if iteration >= 0:
                    timings[enabled].append(duration)
        old, new = (median(times) for times in timings.values())
        print('competitive' if competitive else 'self-play', 'positions', len(boards),
              'baseline sims/s', round(args.simulations*len(boards)/old, 1),
              'candidate sims/s', round(args.simulations*len(boards)/new, 1),
              'speedup', round(old/new, 4), 'identical root results', flush=True)


if __name__ == '__main__':
    main()
