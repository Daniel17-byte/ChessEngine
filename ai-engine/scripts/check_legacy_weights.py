"""Verify legacy weights and board encoding without starting training."""
import argparse
import json

import chess
import torch

from config import paths
from models.chess_net import load_chessnet_auto
from training.common.encoding import encode_board


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="*", default=["trained_model_white.pth", "trained_model_black.pth"])
    args = parser.parse_args()
    n_moves = len(json.loads(paths.MAPPING.read_text()))
    for name in args.models:
        path = paths.resolve_weights(name)
        if not path.is_file():
            print(f"Model absent: {path}")
            continue
        model = load_chessnet_auto(path, n_moves, "cpu")
        print(path.name, sum(p.sum().item() for p in model.parameters()))
    board = chess.Board("rn1qkbnr/pp3ppp/4p3/2pp4/3P1B2/2P5/PP2PPPP/RN1QKBNR w KQkq - 0 5")
    tensor = encode_board(board)
    print("Encoding:", torch.unique(tensor))
    print("Normalizat:", torch.unique((tensor - tensor.mean()) / (tensor.std() + 1e-5)))


if __name__ == "__main__":
    main()
