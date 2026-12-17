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


def clock_states(path, positions, depth):
    from integrations.lichess.lichess_bot import clock_limits
    wanted = {(gid, b.ply()+1): (b, move) for gid, b, move, _ in positions}
    states = {}
    with path.open(encoding='utf8') as stream:
        while game := chess.pgn.read_game(stream):
            gid = game.headers.get('GameId')
            if not any(key[0] == gid for key in wanted):
                continue
            seconds, inc = map(int, game.headers['TimeControl'].split('+'))
            state = dict(wtime=seconds*1000, btime=seconds*1000, winc=inc*1000, binc=inc*1000)
            extra = {True: 0, False: 0}
            board = game.board()
            for node in game.mainline():
                side = board.turn
                key = gid, board.ply()+1
                plan = clock_limits(state, side, depth, 4000, 'model', extra[side])
                extra[side] = plan[2] - depth
                if key in wanted:
                    expected, move = wanted[key]
                    if board.move_stack != expected.move_stack or board.fen() != expected.fen() or move != node.move:
                        raise ValueError(f'History mismatch {key}')
                    states[key] = (state.copy(), plan)
                if node.clock() is None:
                    raise ValueError(f'Missing clock {key}')
                state['wtime' if side else 'btime'] = round(node.clock()*1000)
                board.push(node.move)
    if wanted.keys() != states.keys():
        raise ValueError(f'Missing clocks for {wanted.keys() - states.keys()}')
    return states


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pgn', type=Path, default=Path(__file__).with_name('mistakes.json'))
    parser.add_argument('--output', type=Path, default=Path('outputs/analysis/replay.json'))
    parser.add_argument('--depth', type=int, default=5)
    parser.add_argument('--clocks', type=Path, help='Lichess PGN with clock annotations')
    parser.add_argument('--seconds', type=float, default=.7)
    parser.add_argument('--judge-depth', type=int, default=16)
    args = parser.parse_args()
    torch.set_num_threads(2)
    bot = ChessAI(default_strategy='model', shared_inference=True)
    positions = list(cases(args.pgn))
    clocks = clock_states(args.clocks, positions, args.depth) if args.clocks else {}
    results = []
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        for game, board, old, target in positions:
            bot._recent_predictions.clear()
            state, (normal, maximum, depth, _) = clocks.get(
                (game, board.ply()+1), (None, (None, args.seconds, args.depth, 0)))
            start = time.monotonic()
            move = bot.get_best_move_from_model(board, top_n=3, depth=depth, deadline=start+maximum,
                                                extend_search=depth > args.depth,
                                                soft_deadline=start+normal if normal is not None else None)
            ms = round((time.monotonic()-start)*1000)
            choices = list(dict.fromkeys([old, target, move]))
            lines = engine.analyse(board, chess.engine.Limit(depth=args.judge_depth), game=object(),
                                   root_moves=choices, multipv=len(choices))
            scores = {info['pv'][0].uci(): str(info['score'].pov(board.turn)) for info in lines}
            results.append(dict(game=game, ply=board.ply()+1, original=old.uci(), reference=target.uci(),
                                clocks=state, normal=normal, maximum=maximum, chosen=move.uci(), scores=scores, ms=ms, depth=bot.last_depth, stats=dict(bot.last_search)))
            print(game, board.san(move), scores[move.uci()], ms, flush=True)
    if not results:
        parser.error('No annotated alternatives in PGN')
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(dict(model=bot.model_id, conversion=os.getenv('CHESS_CONVERSION', '1'), settings=vars(args), cases=results),default=str,indent=2))
    print(len(results), 'positions,', sum(r['chosen']==r['reference'] for r in results), 'reference matches,',
          sum(r['chosen']==r['original'] for r in results), 'original moves')


if __name__ == '__main__':
    main()
