"""Compare the previous and native MCTS drivers on the same local model."""
import argparse
import statistics
import time

import chess
import torch

from core.chess_ai import ChessAI
from models.accelerated import configure_bot
from models.production_models import DEFAULT_MODEL, MODELS, model_path


def compare(engine, boards, rounds, simulations):
    timings = [[], []]
    for i in range(-1, rounds * len(boards)):  # Discard one warm-up pair.
        board = boards[i % len(boards)]
        results = []
        for native in (i % 2, 1 - i % 2):
            engine.rust_driver = bool(native)
            engine.reset_tree()
            engine.clear_cache()
            start = time.perf_counter()
            move = engine.search(board, simulations, mate_depth=1)
            elapsed = time.perf_counter() - start
            if i >= 0:
                timings[native].append(elapsed * 1000)
            if not (engine.last_native_driver == engine.last_native_runner == bool(native)
                    and engine.last_native_control):
                raise RuntimeError("Unexpected MCTS path. Check Rust build and environment flags.")
            results.append((move, [(c.move, c.visit_count, c.total_value) for c in engine._root.children]))
        if results[0] != results[1]:
            raise AssertionError(f"Different root statistics on {board.fen()} at pair {i}")
    old, new = map(statistics.median, timings)
    print(f"{len(timings[0])} matching pairs | median previous={old:.3f} ms native={new:.3f} ms")
    engine.rust_driver = True
    for board in boards[1:]:
        engine.reset_tree()
        engine.clear_cache()
        move = engine.search(board, 384, mate_depth=3, deadline=time.monotonic() + 3)
        if not (move in board.legal_moves and engine.last_native_driver
                and engine.last_native_runner and engine.last_native_review):
            raise RuntimeError(f"Native review not reached or illegal move on {board.fen()}")
        print(f"review move={move} depth={engine.last_review.get('depth')} "
              f"native_coreml_evals={engine.last_review.get('native_coreml_evals', 0)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', choices=MODELS, default=DEFAULT_MODEL)
    parser.add_argument('--backend', choices=['coreml', 'mixed', 'both'], default='both')
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--simulations', type=int, default=256)
    args = parser.parse_args()
    if args.rounds < 1 or args.simulations < 1:
        parser.error('rounds and simulations must be positive')
    torch.set_num_threads(4)
    path = str(model_path(args.model))
    bot = ChessAI(default_strategy='mcts', model_id=args.model, shared_inference=True, inference_path=path)
    engine = bot.mcts
    engine.full_search = engine.retain_root = engine.draw_on_threefold = True
    engine.batch_size = 32
    engine.set_leaf_workers(2)
    boards = []
    for line in ('', 'e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3', 'd4 d5 c4 e6 Nc3 Nf6 Bg5 Be7 e3'):
        board = chess.Board()
        for san in line.split():
            board.push_san(san)
        boards.append(board)
    for backend in (('coreml', 'mixed') if args.backend == 'both' else (args.backend,)):
        active = configure_bot(bot, backend, path)
        if active != backend:
            raise RuntimeError(f"Requested {backend}, got {active}. Check model export and device.")
        print(args.model, active, flush=True)
        compare(engine, boards, args.rounds, args.simulations)


if __name__ == '__main__':
    main()
