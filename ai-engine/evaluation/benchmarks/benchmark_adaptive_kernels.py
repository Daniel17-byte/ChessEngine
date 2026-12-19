"""Alternate the old and new kernels with identical Miguel V2 inference."""
import csv
import statistics
import time
import chess
import torch
from core.chess_ai import ChessAI
from evaluation.benchmarks.miguel_agreement import REFERENCE
from search import mcts, mobility, mcts_defense
from search.native_search import adaptive


def main():
    if adaptive is None:
        raise RuntimeError('Build fastgame.search with setup_cython.py first')
    torch.set_num_threads(4)
    m = ChessAI(default_strategy='mcts', model_id='miguelV2_best.pth', shared_inference=True).mcts
    m.full_search = True
    m.batch_size = 32
    with REFERENCE.open() as f:
        boards = [chess.Board(row['fen']) for row in csv.DictReader(f)][:48]
    results = [[], []]
    matches = 0
    for i, b in enumerate([boards[0], *boards]):
        choices = []
        for enabled in (i % 2, 1 - i % 2):
            mcts.kernels = mobility.adaptive = mcts_defense.adaptive = adaptive if enabled else None
            m.reset_tree()
            m.clear_cache()
            start = time.perf_counter()
            root = m._acquire_root(b)
            m._run_simulations(root, b, 128, float('inf'), competitive=True)
            if i:
                results[enabled].append(time.perf_counter() - start)
            choices.append(root.best_move_by_visits())
        matches += int(i > 0 and choices[0] == choices[1])
    print('Same moves', matches, '/', len(boards))
    for label, times in zip(('previous','native'), results):
        print(label, 'total seconds', sum(times), 'median ms', statistics.median(times)*1000,
              'sim/s', 128*len(times)/sum(times))


if __name__ == '__main__':
    main()
