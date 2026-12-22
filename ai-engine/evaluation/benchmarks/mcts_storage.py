"""Measure live tree nodes and MCTS throughput with identical adaptive settings."""
import argparse
import gc
import json
import os
from pathlib import Path
import random
from statistics import median
import time

import chess
import torch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--positions', type=int, default=12)
    parser.add_argument('--simulations', type=int, default=2048)
    parser.add_argument('--device', choices=['mps', 'cpu', 'cuda'], default='cpu')
    parser.add_argument('--compare', choices=['policy','parallel','buffer','tuning','all','fp16','delta','zero-copy','arena','fast','puct','control'])
    parser.add_argument('--workers', type=int, choices=range(2, 17), help='Compare serial with parallel leaves')
    parser.add_argument('--pipeline-only', action='store_true', help='Compare Rust feature encoding and direct tree calls')
    parser.add_argument('--board-only', action='store_true', help='Compare Rust board traversal only')
    parser.add_argument('--tt-only', action='store_true', help='Use lazy Rust nodes in both arms')
    args = parser.parse_args()
    if sum((args.board_only, args.tt_only, args.pipeline_only, bool(args.workers), bool(args.compare))) > 1:
        parser.error('Choose one comparison')
    if min(args.simulations, args.positions) < 1:
        parser.error('Use positive counts')
    os.environ['CHESS_INFERENCE_DEVICE'] = args.device
    from core.chess_ai import ChessAI
    torch.set_num_threads(8)
    m = ChessAI(default_strategy='mcts', shared_inference=True).mcts
    if not hasattr(m.rust, 'Predictions'):
        parser.error('Build the Rust module first')
    m.full_search = m.draw_on_threefold = m.dynamic_batches = True
    m.batch_size = 128
    fens = json.loads(Path(__file__).with_name('middle1000.json').read_text())
    if args.positions > len(fens):
        parser.error(f'At most {len(fens)} positions available')
    if args.compare and not hasattr(m.rust.Rollouts, 'parallel'):
        parser.error('Rebuild Rust before comparing pipeline options')
    if args.compare in ('buffer', 'tuning', 'all') and m.device.type not in ('mps', 'cuda'):
        parser.error('GPU comparisons require --device mps or --device cuda')
    fp32 = m.model
    if args.compare == 'fp16':
        if m.device.type != 'mps':
            parser.error('FP16 comparison requires MPS')
        import copy
        from models.accelerated import Half
        fp16 = Half(copy.deepcopy(fp32)).eval()
    errors = []
    top_matches = 0
    if args.compare in ('arena','fast','puct') and not hasattr(m.rust, 'ArenaNode'):
        parser.error('Rebuild Rust for arena support')
    if args.compare in ('delta', 'fast') and not hasattr(m.rust, 'encode_delta'):
        parser.error('Rebuild Rust for incremental encoding')
    if args.compare in ('zero-copy','fast') and not getattr(m.rust, 'BUFFER', False):
        parser.error('Rebuild Rust with Python 3.11+ buffer support')
    sample = random.Random(1703).sample(fens, args.positions)
    m.set_leaf_workers(args.workers or 1)
    pool = m.leaf_pool
    stats = {False: [], True: []}
    arena_slots = []
    same = identical = buffered = measured = 0
    for i, fen in enumerate([sample[0], *sample]):
        board = chess.Board(fen)
        results = []
        for enabled in (bool(i % 2), not bool(i % 2)):
            m.reset_tree()
            m.rust_tree = m.rust_rollouts = enabled or args.tt_only or args.board_only or args.pipeline_only
            m.rust_tt = enabled or args.board_only or args.pipeline_only
            m.rust_board = args.pipeline_only or (enabled and args.board_only)
            m.rust_pipeline = args.pipeline_only and enabled
            if args.compare:
                m.rust_tree = m.rust_rollouts = m.rust_tt = m.rust_board = m.rust_pipeline = True
                m.rust_control = enabled or args.compare != 'control'
                m.compact_policy = enabled or args.compare not in ('policy', 'all')
                m.tree_workers = 2 if enabled and args.compare in ('parallel', 'all', 'puct') else 1
                m.double_buffer = enabled and args.compare in ('buffer', 'all')
                m.tune_batches = enabled and args.compare in ('tuning', 'all')
                m.zero_copy = enabled or args.compare not in ('zero-copy', 'fast')
                m.incremental = enabled and args.compare in ('delta', 'fast')
                m.arena = args.compare == 'puct' or (enabled and args.compare in ('arena','fast'))
                if args.compare == 'fp16':
                    m.model = fp16 if enabled else fp32
            if args.workers:
                m.rust_tree = m.rust_rollouts = m.rust_tt = m.rust_board = m.rust_pipeline = True
                m.leaf_pool = pool if enabled else None
            m._cache = m.new_cache()
            m.clear_cache()
            gc.collect()
            start = time.monotonic()
            root = m._acquire_root(board)
            visits = m._run_simulations(root, board, args.simulations, float('inf'), competitive=True)
            duration = time.monotonic() - start
            if args.compare == 'control' and m.last_native_control != enabled:
                raise RuntimeError('Unexpected MCTS control backend')
            if m.rust_board and not m.last_native_board:
                raise RuntimeError('Rust board unavailable for this search')
            if m.rust_pipeline and not m.last_native_pipeline:
                raise RuntimeError('Rust inference pipeline unavailable')
            results.append((root.best_move_by_visits(),
                            [(c.move, c.visit_count, c.total_value) for c in root.children]))
            if i and enabled:
                buffered += m.last_buffered
                measured += sum(m._tuner.samples.values()) if m._tuner else 0
            if i:
                gc.collect()
                if hasattr(root, "arena_size"):
                    arena_slots.append(root.arena_size)
                nodes = sum(type(obj) is type(root) for obj in gc.get_objects())
                stats[enabled].append((visits, duration, nodes, m.cache_hits))
            del root
        if i and args.compare == 'fp16':
            with torch.inference_mode():
                x = torch.from_numpy(m._encode_native([m._position_key(board)])).to(m.device)
                a, b = fp32(x), fp16(x)
                ids = [m.move_to_idx[mv.uci()] for mv in board.legal_moves if m.move_to_idx[mv.uci()] < a[0].shape[1]]
                if not all(torch.isfinite(t).all() for t in (*a, *b)):
                    raise ValueError('Non-finite network predictions')
                errors.append(abs(a[1].item() - b[1].item()))
                top_matches += int(a[0][0,ids].argmax().item() == b[0][0,ids].argmax().item())
        if i:
            same += results[0][0] == results[1][0]
            identical += results[0] == results[1]
    for enabled, rows in stats.items():
        visits, times, nodes, hits = zip(*rows)
        print('candidate' if enabled else 'baseline', 'sims/s', round(sum(visits)/sum(times)),
              'median GC-tracked nodes', median(nodes), 'hits', sum(hits), 'visits', sum(visits))
    if arena_slots:
        print('median Rust arena slots including unvisited edges', median(arena_slots))
    if errors:
        print('policy top matches', top_matches, 'value MAE', sum(errors)/len(errors), 'max error', max(errors))
    print('double buffered', buffered, 'throughput samples', measured)
    print('same move', same, 'identical root stats', identical, 'positions', args.positions)


if __name__ == '__main__':
    main()
