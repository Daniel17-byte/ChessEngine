"""Measure immediate mate threats BEFORE the recorded blunder in mate-in-one puzzles."""
from config import paths as layout
import argparse
import csv
import itertools
from pathlib import Path
from unittest.mock import patch

import chess
import torch
from core.chess_ai import ChessAI
from search.repetition import prefer_progress, protected_move
from search.mate_search import forced_mate
from models.production_models import available_models


def concedes_mate(board, move):
    # Independent reference, checking every legal reply with python-chess.
    board.push(move)
    try:
        if board.is_game_over():
            return False
        for reply in board.legal_moves:
            board.push(reply)
            mate = board.is_checkmate()
            board.pop()
            if mate:
                return True
        return False
    finally:
        board.pop()


def benchmark(model_id, mate, count):
    bot = ChessAI(default_strategy="model", model_id=model_id)
    before = after = forced = total = 0
    with layout.PUZZLE_CSV.open() as stream:
        rows = (r for r in csv.DictReader(stream) if f"mateIn{mate}" in r["Themes"].split())
        for row in itertools.islice(rows, count):
            board = chess.Board(row["FEN"])
            with patch('core.chess_ai.tactical_choice', prefer_progress if mate == 1 else protected_move):
                original = bot.select_move(board, "model")
            updated = bot.select_move(board, "model")
            total += 1
            def loss(move):
                if mate == 1:
                    return concedes_mate(board, move)
                board.push(move)
                try:
                    return not board.is_game_over() and bool(forced_mate(board, 3))
                finally:
                    board.pop()
            old_loss = loss(original)
            new_loss = loss(updated)
            before += old_loss
            after += new_loss
            if mate == 1 and (old_loss or new_loss):
                forced += all(concedes_mate(board, m) for m in board.legal_moves)
    print(f'{model_id}: {total} positions, mate in <={mate} before={before} after={after}',
          f'unavoidable={forced}' if mate == 1 else '')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mate', type=int, choices=[1, 2], default=1)
    parser.add_argument('--count', type=int, default=300)
    args = parser.parse_args()
    torch.set_num_threads(4)
    for model in available_models():
        if model["available"]:
            benchmark(model["id"], args.mate, args.count)
