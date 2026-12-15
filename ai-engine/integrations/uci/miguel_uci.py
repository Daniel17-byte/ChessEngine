"""Minimal UCI adapter: fixed policy-only play (top_n=1, depth=1)."""
from config import paths as layout
import argparse
import contextlib
import os
import sys
from pathlib import Path
import chess

ROOT = layout.ROOT


def parse_position(command):
    words=command.split()
    split=words.index('moves') if 'moves' in words else len(words)
    board=chess.Board() if words[1]=='startpos' else chess.Board(' '.join(words[2:split]))
    for move in words[split+1:]:board.push_uci(move)
    return board


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-path',type=Path,default=layout.PRODUCTION/'miguelV2_best.pth')
    parser.add_argument('--threads',type=int,default=1)
    args=parser.parse_args()
    if args.threads<1:parser.error('threads must be positive')
    # Protocol stdout must contain only UCI messages, including during imports.
    bot=None
    def load():
        nonlocal bot
        if bot is not None:return
        with contextlib.redirect_stdout(sys.stderr):
            import torch
            from core.chess_ai import ChessAI
            from models.chess_net import load_chessnet_auto
            torch.set_num_threads(args.threads)
            bot=ChessAI(default_strategy='model',load_model_from_disk=False)
            bot.model=load_chessnet_auto(args.model_path,len(bot.idx_to_move),bot.device)
            bot.model.eval()
            bot.mcts.model=bot.model
    board=chess.Board()
    for raw in sys.stdin:
        command=raw.strip()
        if command=='uci':
            print('id name Miguel policy depth 1\nid author ChessEngine\nuciok',flush=True)
        elif command=='isready':
            load()
            print('readyok',flush=True)
        elif command=='ucinewgame':
            board=chess.Board()
        elif command.startswith('position '):
            board=parse_position(command)
        elif command=='go' or command.startswith('go '):
            load()
            with contextlib.redirect_stdout(sys.stderr):
                move=bot.get_best_move_from_model(board,top_n=1,depth=1)
            if move is not None and move not in board.legal_moves:
                raise RuntimeError('Illegal model move')
            print('info depth 1',flush=True)
            print('bestmove '+(move.uci() if move else '0000'),flush=True)
        elif command=='quit':
            break
        # No pondering/search task exists: stop and setoption need no action.


if __name__=='__main__':
    os.chdir(ROOT)
    main()
