"""Replay annotated PGN decisions with full repetition history. Stockfish only judges."""
import argparse
import json
import os
from pathlib import Path
import time
import chess.engine
import chess.pgn
import torch
from core.chess_ai import ChessAI
from integrations.stockfish.stockfish_path import stockfish_path


def cases(path):
    if path.suffix == ".json":
        for game, fen, moves, old, target in json.loads(path.read_text()):
            board = chess.Board(fen)
            for move in moves.split():
                board.push_uci(move)
            yield game, board, board.parse_uci(old), board.parse_uci(target)
        return
    with path.open(encoding='utf8') as stream:
        while game := chess.pgn.read_game(stream):
            if game.errors:
                raise ValueError(game.errors)
            for node in game.mainline():
                if len(node.parent.variations) > 1:
                    yield game.headers.get('GameId', '?'), node.parent.board(), node.move, node.parent.variations[1].move


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pgn', type=Path, default=Path(__file__).with_name('mistakes.json'))
    parser.add_argument('--output', type=Path, default=Path('outputs/analysis/replay.json'))
    parser.add_argument('--depth', type=int, default=5)
    parser.add_argument('--seconds', type=float, default=.7)
    parser.add_argument('--judge-depth', type=int, default=16)
    args = parser.parse_args()
    torch.set_num_threads(2)
    bot = ChessAI(default_strategy='model', shared_inference=True)
    results = []
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        for game, board, old, target in cases(args.pgn):
            bot._recent_predictions.clear()
            start = time.monotonic()
            move = bot.get_best_move_from_model(board, top_n=3, depth=args.depth, deadline=start+args.seconds)
            ms = round((time.monotonic()-start)*1000)
            choices = list(dict.fromkeys([old, target, move]))
            lines = engine.analyse(board, chess.engine.Limit(depth=args.judge_depth), game=object(),
                                   root_moves=choices, multipv=len(choices))
            scores = {info['pv'][0].uci(): str(info['score'].pov(board.turn)) for info in lines}
            results.append(dict(game=game, ply=board.ply()+1, original=old.uci(), reference=target.uci(),
                                chosen=move.uci(), scores=scores, ms=ms, depth=bot.last_depth, stats=dict(bot.last_search)))
            print(game, board.san(move), scores[move.uci()], ms, flush=True)
    if not results:
        parser.error('No annotated alternatives in PGN')
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(dict(model=bot.model_id, conversion=os.getenv('CHESS_CONVERSION', '1'), settings=vars(args), cases=results),default=str,indent=2))
    print(len(results), 'positions,', sum(r['chosen']==r['reference'] for r in results), 'reference matches,',
          sum(r['chosen']==r['original'] for r in results), 'original moves')


if __name__ == '__main__':
    main()
