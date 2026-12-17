"""Offline paired search benchmark. Run with python -m evaluation.benchmarks.compare_search."""
import argparse
import json
import os
from pathlib import Path
from statistics import mean
import time
from unittest.mock import patch

import chess
import chess.engine
import torch

from core.chess_ai import ChessAI
from evaluation.benchmarks.benchmark_policy_search import LINES
from integrations.stockfish.stockfish_path import stockfish_path

FLAGS = ('NULL_MOVE', 'PVS', 'LMR', 'CHECK_EXTENSIONS')


def positions(path):
    if path:
        for line in path.read_text().splitlines():
            if line.strip() and not line.startswith('#'):
                yield chess.Board(line.strip())
        return
    for line in LINES:
        board = chess.Board()
        for san in line.split():
            board.push_san(san)
        yield board
    yield chess.Board('4r3/1k6/pp3r2/1b2P2p/3R1p2/P1R2P2/1P4PP/6K1 w - - 0 35')
    yield chess.Board('4k3/8/2p5/3p4/8/8/8/3QK3 w - - 0 1')
    yield chess.Board('8/5pk1/6p1/7p/3P4/5KP1/5P1P/8 w - - 0 35')


def play(bot, board, args, enabled):
    flags = {'CHESS_' + flag: str(int(enabled or args.feature not in ('all', flag)))
             for flag in FLAGS}
    if args.feature == 'TACTICAL':
        flags['CHESS_TACTICAL'] = str(int(enabled))
    with patch.dict(os.environ, flags):
        bot._recent_predictions.clear()
        start = time.monotonic()
        move = bot.get_best_move_from_model(board, top_n=3, depth=args.depth,
                                            deadline=start + args.seconds)
        elapsed = time.monotonic() - start
    if move not in board.legal_moves:
        raise ValueError(f'Illegal move {move} in {board.fen()}')
    return dict(move=move.uci(), ms=round(elapsed * 1000, 1),
                depth=bot.last_depth, stats=dict(bot.last_search))


def judge(engine, board, rows, depth):
    def analyse(moves=None):
        info = engine.analyse(board, chess.engine.Limit(depth=depth),
                              root_moves=moves, game=object())
        return info['pv'][0], info['score'].pov(board.turn)

    best, reference = analyse()
    scores = {best.uci(): reference}
    for row in rows.values():
        uci = row['move']
        if uci not in scores:
            scores[uci] = analyse([board.parse_uci(uci)])[1]
        score = scores[uci]
        row['score'] = str(score)
        row['match'] = uci == best.uci()
        # Mate distances are not centipawns.
        row['loss_cp'] = (None if reference.is_mate() or score.is_mate()
                          else max(0, reference.score() - score.score()))
    return dict(fen=board.fen(), best=best.uci(), reference=str(reference), **rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--feature', choices=('all', *FLAGS), default='all')
    parser.add_argument('--fen-file', type=Path, help='One FEN per line')
    parser.add_argument('--depth', type=int, default=7)
    parser.add_argument('--seconds', type=float, default=6.)
    parser.add_argument('--judge-depth', type=int, default=16)
    parser.add_argument('--output', type=Path, default=Path('outputs/search_ab.json'))
    args = parser.parse_args()
    boards = list(positions(args.fen_file))
    if not boards or any(not b.is_valid() or b.is_game_over() for b in boards):
        parser.error('Expected valid, playable positions')
    if min(args.seconds, args.depth, args.judge_depth) <= 0:
        parser.error('Depths and time must be positive')
    torch.set_num_threads(4)
    bot = ChessAI(default_strategy='model', shared_inference=True)
    records = []
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        engine.configure({'Threads': 1, 'Hash': 32})
        for i, board in enumerate(boards):
            order = ('off', 'on') if i % 2 == 0 else ('on', 'off')
            rows = {k: play(bot, board.copy(), args, k == 'on') for k in order}
            records.append(judge(engine, board, rows, args.judge_depth))
        report = dict(model=bot.model_id, device=str(bot.device), judge=engine.id,
                      settings=vars(args), positions=records)
    paired = [r for r in records if all(r[k]['loss_cp'] is not None for k in ('off','on'))]
    for k in ('off', 'on'):
        report[k] = dict(mean_cp=mean(r[k]['loss_cp'] for r in paired) if paired else None,
                         cp_samples=len(paired), matches=sum(r[k]['match'] for r in records),
                         mean_ms=mean(r[k]['ms'] for r in records),
                         mean_depth=mean(r[k]['depth'] for r in records))
        print(k, report[k])
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(report, indent=2, default=str) + '\n')


if __name__ == '__main__':
    main()
