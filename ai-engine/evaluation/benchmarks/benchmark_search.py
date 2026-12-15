"""Run twice, with CHESS_NATIVE_SEARCH=0 and 1, to compare identical workloads."""
import time
import statistics
import chess
import torch
from core.chess_ai import ChessAI
from search.mate_search import forced_mate
from search.mcts import _Node
from training.supervised.train_csv import build_chunk_tensors


def measure(label, fn, loops):
    result = fn()
    samples = []
    for _ in range(5):
        start = time.perf_counter()
        for _ in range(loops):
            fn()
        samples.append((time.perf_counter() - start) * 1000 / loops)
    print(f'{label}: {statistics.median(samples):.4f} ms', result if isinstance(result, chess.Move) else '', flush=True)


if __name__ == '__main__':
    import argparse
    argparse.ArgumentParser(description=__doc__).parse_args()
    torch.set_num_threads(4)
    bot = ChessAI(default_strategy='model')
    board = chess.Board()
    for move in 'e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7'.split():
        board.push_san(move)
    print('Node implementation:', _Node.__module__)
    root = _Node()
    root.visit_count = 100
    root.children = [_Node(root, move, 0.03) for move in board.legal_moves]
    measure('select', root.best_child, 1000)
    measure('mate depth 3', lambda: forced_mate(board, 3), 10)
    measure('model', lambda: bot.select_move(board, 'model'), 5)
    measure('CSV mask + encode 256', lambda: build_chunk_tensors(
        [board]*256, [0]*256, [0.]*256, bot.move_to_idx, len(bot.idx_to_move), True, bot.mcts.move_index), 2)

    def search():
        bot.mcts.reset_tree()
        bot.mcts.clear_cache()
        return bot.select_move(board, 'mcts')
    measure('MCTS 200', search, 1)

    # Replay the same predictions to isolate tree, encoding and policy costs.
    batches = []
    hook = bot.model.register_forward_hook(
        lambda module, inputs, output: batches.append((inputs[0].clone(), output)))
    expected = search()
    hook.remove()

    def replay(inputs):
        original, output = next(predictions)
        assert torch.equal(inputs, original)
        return output

    def replay_search():
        global predictions
        predictions = iter(batches)
        move = search()
        assert move == expected and next(predictions, None) is None
        return move

    bot.mcts.model = replay
    measure('MCTS 200 with recorded predictions', replay_search, 2)
