"""Reproducible, offline policy-search timing. Run from ai-engine as a module."""
import statistics
import time

import chess
import torch

from core.chess_ai import ChessAI

LINES = (
    "e4 c5 Nf3 d6 d4 cxd4 Nxd4",
    "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7",
    "d4 d5 c4 e6 Nc3 Nf6 Bg5",
)


def main():
    torch.set_num_threads(4)
    ai = ChessAI(default_strategy="model", shared_inference=True)
    print(ai.model_id, ai.device)
    for line in LINES:
        board = chess.Board()
        for san in line.split():
            board.push_san(san)
        samples = []
        for _ in range(4):
            ai._recent_predictions.clear()
            start = time.monotonic()
            move = ai.get_best_move_from_model(board, top_n=3, depth=4, deadline=start+3)
            samples.append(time.monotonic()-start)
            assert move in board.legal_moves and ai.last_depth == 4
        print(line, board.san(move), round(statistics.median(samples[1:])*1000,1),
              'ms', dict(ai.last_search))


if __name__ == '__main__':
    main()
