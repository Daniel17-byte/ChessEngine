"""Offline regression set with real history. Stockfish judges after MCTS returns."""
import argparse
import json
from pathlib import Path
import time

import chess.engine
import torch

from core.chess_ai import ChessAI
from evaluation.benchmarks.postgame import snapshot
from evaluation.benchmarks.replay_mistakes import cases
from integrations.stockfish.stockfish_path import stockfish_path
from models.accelerated import configure_bot
from models.production_models import model_path, DEFAULT_MODEL, MODELS
from runtime.job_supervisor import atomic_json


def positions(recent):
    seen = set()
    for row in cases(Path(__file__).with_suffix('.json')):
        game, board, _, _ = row
        seen.add((game, board.ply()))
        yield row
    if not recent:
        return
    for item in snapshot():
        b = chess.Board(item['fen'])
        for uci in item['moves'].split():
            b.push_uci(uci)
        key = item['game'], b.ply()
        if key in seen:
            continue
        seen.add(key)
        yield item['game'], b, b.parse_uci(item['original']), b.parse_uci(item['solution'])
        recent -= 1
        if not recent:
            break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', choices=MODELS, default=DEFAULT_MODEL)
    parser.add_argument('--backend', choices=['torch', 'mixed', 'coreml'], default='torch')
    parser.add_argument('--simulations', type=int, default=12000)
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--depth', type=int, default=6)
    parser.add_argument('--judge-depth', type=int, default=18)
    parser.add_argument('--recent', type=int, default=0, help='Add up to 100 recent distinct postgame errors')
    parser.add_argument('--output', type=Path, default=Path('outputs/analysis/mcts_conflicts.json'))
    args = parser.parse_args()
    if not 0 <= args.recent <= 100 or min(args.simulations, args.depth, args.judge_depth) < 1 or not 0 < args.seconds <= 600:
        parser.error('Invalid search budgets or recent count')
    torch.set_num_threads(4)
    bot = ChessAI(default_strategy='mcts', model_id=args.model, shared_inference=True)
    if args.backend != 'torch':
        active = configure_bot(bot, args.backend, str(model_path(args.model)))
        if active != args.backend:
            parser.error(f'Requested {args.backend}, got {active}')
    m = bot.mcts
    m.draw_on_threefold = m.retain_root = True
    m.batch_size = 32
    m.set_leaf_workers(2)
    settings = {k: v for k, v in vars(args).items() if k != 'output'}
    settings.update(device=str(bot.device), batch_size=m.batch_size)
    last = json.loads(args.output.read_text()) if args.output.exists() else {}
    results = []
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as judge:
        settings['judge'] = judge.id['name']
        previous = {r['id']: r for r in last.get('cases', [])} if last.get('settings') == settings else {}
        for game, board, old, target in positions(args.recent):
            m.reset_tree()
            m.clear_cache()
            start = time.monotonic()
            chosen = m.search(board, args.simulations, mate_depth=args.depth, deadline=start + args.seconds)
            ms = round((time.monotonic() - start) * 1000)
            choices = list(dict.fromkeys([old, target, chosen]))
            lines = judge.analyse(board, chess.engine.Limit(depth=args.judge_depth), game=object(),
                                  root_moves=choices, multipv=len(choices))
            scores = {v['pv'][0].uci(): v['score'].pov(board.turn).score(mate_score=10000) for v in lines}
            key = f'{game}/{board.ply()+1}'
            loss = max(scores.values()) - scores[chosen.uci()]
            delta = previous[key]['loss'] - loss if key in previous else None
            results.append(dict(id=key, fen=board.fen(), played=old.uci(), target=target.uci(),
                                chosen=chosen.uci(), loss=loss, improvement_cp=delta, scores=scores,
                                simulations=m.last_simulations, ms=ms, review=m.last_review))
            print(key, board.san(chosen), 'reference', board.san(target), 'loss', loss,
                  'sims', m.last_simulations, 'ms', ms, 'delta', delta, flush=True)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    if last:
        atomic_json(args.output.with_suffix('.previous.json'), last)
    atomic_json(args.output, dict(settings=settings, cases=results))
    print(len(results), 'positions,', sum(r['chosen']==r['target'] for r in results), 'reference matches,',
          sum(r['chosen']==r['played'] for r in results), 'original moves')


if __name__ == '__main__':
    main()
