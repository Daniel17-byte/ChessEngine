"""Compare independent sequential MCTS lines with concurrent shared inference."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
from time import perf_counter

import chess
import torch

from search.shared_inference import SharedInference


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--device', choices=['mps', 'cpu', 'cuda'], default='cpu')
    parser.add_argument('--workers', type=int, choices=range(2, 5), default=2)
    parser.add_argument('--positions', type=int, default=8)
    parser.add_argument('--simulations', type=int, default=2048)
    args = parser.parse_args()
    fens = json.loads(Path(__file__).with_name('middle1000.json').read_text())
    if not 1 <= args.positions <= len(fens) or args.simulations < 1:
        parser.error('Invalid position or simulation count')
    os.environ['CHESS_INFERENCE_DEVICE'] = args.device
    from core.chess_ai import ChessAI
    from integrations.lichess.lichess_bot import isolated_bot
    torch.set_num_threads(8)
    bot = ChessAI(default_strategy='mcts', shared_inference=True)
    m = bot.mcts
    m.full_search = m.draw_on_threefold = m.dynamic_batches = True
    m.batch_size = 128
    m.rust_tree = m.rust_rollouts = m.rust_tt = m.rust_board = m.rust_pipeline = True
    sample = random.Random(1703).sample(fens, args.positions)
    durations = [0., 0.]
    visits = [0, 0]
    total = same = same_visits = identical = batches = reused = rows = 0

    def search(board, queue=None):
        tree = isolated_bot(bot).mcts
        tree.shared_queue = queue
        root = tree._acquire_root(board)
        n = tree._run_simulations(root, board, args.simulations, float('inf'), competitive=True)
        return n, root.best_move_by_visits(), [(c.move, c.visit_count, c.total_value) for c in root.children]

    for i, fen in enumerate([sample[0], *sample]):
        board = chess.Board(fen)
        _, replies = bot._top_legal_model_moves(board, bot._predict_policy(board, {}), args.workers)
        lines = []
        for reply in replies:
            child = board.copy()
            child.push(reply)
            if not child.is_game_over():
                lines.append(child)
        results = {}
        for parallel in (i % 2, 1 - i % 2):
            start = perf_counter()
            if parallel:
                with SharedInference(m.model, m.device) as queue, ThreadPoolExecutor(args.workers) as pool:
                    results[1] = list(pool.map(lambda b: search(b, queue), lines))
                if i:
                    batches += queue.batches
                    reused += queue.reused
                    rows += queue.rows
            else:
                results[0] = [search(b) for b in lines]
            if i:
                durations[parallel] += perf_counter() - start
                visits[parallel] += sum(r[0] for r in results[parallel])
        if i:
            for a, b in zip(results[0], results[1], strict=True):
                total += 1
                same += a[1] == b[1]
                same_visits += [v[:2] for v in a[2]] == [v[:2] for v in b[2]]
                identical += a == b
    for name, count, elapsed in zip(('serial', 'parallel'), visits, durations):
        print(name, round(count / elapsed), 'sims/s', count, 'visits')
    print('lines', total, 'same moves', same, 'same visit distribution', same_visits,
          'identical roots', identical,
          'batches', batches, 'evaluated', rows, 'reused', reused)


if __name__ == '__main__':
    main()
