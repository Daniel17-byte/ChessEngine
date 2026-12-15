"""Measure immediate mate threats BEFORE the recorded blunder in mate-in-one puzzles."""
import csv
import itertools
from pathlib import Path
from unittest.mock import patch

import chess
import torch
from ChessAI import ChessAI
from repetition import prefer_progress
from production_models import available_models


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


def benchmark(model_id):
    bot = ChessAI(default_strategy="model", model_id=model_id)
    before = after = forced = total = 0
    with Path("training-data/lichess_db_puzzle.csv").open() as stream:
        rows = (r for r in csv.DictReader(stream) if "mateIn1" in r["Themes"].split())
        for row in itertools.islice(rows, 300):
            board = chess.Board(row["FEN"])
            with patch('ChessAI.protected_move', prefer_progress):
                original = bot.select_move(board, "model")
            updated = bot.select_move(board, "model")
            total += 1
            old_loss = concedes_mate(board, original)
            new_loss = concedes_mate(board, updated)
            before += old_loss
            after += new_loss
            if old_loss or new_loss:
                forced += all(concedes_mate(board, m) for m in board.legal_moves)
    print(f'{model_id}: {total} positions, mate allowed before={before} after={after} unavoidable={forced}')


if __name__ == "__main__":
    torch.set_num_threads(4)
    for model in available_models():
        if model["available"]:
            benchmark(model["id"])
