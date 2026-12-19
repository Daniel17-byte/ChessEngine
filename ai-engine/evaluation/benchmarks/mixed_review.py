"""Paired MPS vs Core ML Alpha-Beta reviews of identical MPS trees."""
import copy
import csv
import random
import statistics
import time

import chess
import chess.engine
from integrations.stockfish.stockfish_path import stockfish_path
import torch

from core.chess_ai import ChessAI
from evaluation.benchmarks.miguel_agreement import REFERENCE, OUT
from models.accelerated import configure_bot
from models.production_models import DEFAULT_MODEL, model_path
from search.mcts import q_challenger



def main():
    if not torch.backends.mps.is_available():
        raise RuntimeError('Apple GPU required')
    torch.set_num_threads(12)
    bot = ChessAI(default_strategy='mcts', shared_inference=True, model_id=DEFAULT_MODEL)
    m = bot.mcts
    assert m.device.type == 'mps'
    m.full_search = True
    m.batch_size = 32
    if configure_bot(bot, 'mixed', model_path(DEFAULT_MODEL)) != 'mixed':
        raise RuntimeError('Core ML unavailable')
    with REFERENCE.open() as f:
        rows = random.Random(190612).sample(list(csv.DictReader(f)), 64)
    with torch.inference_mode():
        x = torch.zeros(1,18,8,8)
        m.model(x.to('mps'))[0].cpu()
    results = []
    with (OUT/'mixed_depth7.csv').open('w') as f:
        for i,row in enumerate(rows):
            b = chess.Board(row['fen'])
            m.reset_tree()
            m.clear_cache()
            root = m._acquire_root(b)
            m._run_simulations(root,b,512,float('inf'),competitive=True)
            leader = max(root.children,key=lambda n:n.visit_count)
            moves = [n.move for n in sorted(root.children,key=lambda n:(n.visit_count,n.prior),reverse=True)[:5]]
            rival = q_challenger(root,leader)
            if rival and rival.move not in moves:
                moves.append(rival.move)
            result = dict(fen=row['fen'],stockfish=row['stockfish'],initial=leader.move.uci())
            for mode in (('mps','mixed') if i%2 else ('mixed','mps')):
                worker = copy.copy(m)
                worker._cache = m._cache.copy()
                if mode == 'mps':
                    worker.review_model = None
                worker.last_review = {}
                start = time.monotonic()
                move = worker.review_candidates(b, moves, start+.4)
                stats = worker.last_review
                if mode == 'mixed':
                    assert stats['backend'] == 'coreml'
                result[mode+'_ms'] = round((time.monotonic()-start)*1000,2)
                result[mode+'_depth'] = stats['depth']
                result[mode+'_evals'] = stats.get('new_evals',len(worker._cache)-len(m._cache))
                result[mode] = move.uci()
                assert move in b.legal_moves
            results.append(result)
            if not i:
                writer = csv.DictWriter(f, fieldnames=sorted(result))
                writer.writeheader()
            writer.writerow(result)
            f.flush()
            if (i+1)%16==0:
                print(i+1,flush=True)
    for mode in ('mps','mixed'):
        print(mode, [statistics.mean(r[mode+'_'+k] for r in results) for k in ('depth','ms','evals')],
              sum(r[mode]==r['stockfish'] for r in results))
    print('changed',sum(r['mixed']!=r['mps'] for r in results))


def judge():
    with (OUT/'mixed_depth7.csv').open() as f:
        rows = list(csv.DictReader(f))
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        for r in rows:
            if r['mixed']==r['mps']:
                continue
            b = chess.Board(r['fen'])
            choices = [b.parse_uci(r[k]) for k in ('mps','mixed')]
            scores = engine.analyse(b,chess.engine.Limit(time=.2),root_moves=choices,
                                    multipv=2,game=object())
            print(r['fen'],r['mps'],r['mixed'],
                  [(info['pv'][0].uci(),str(info['score'].pov(b.turn))) for info in scores])
    for key in ('mps','mixed'):
        print(key, 'completed depth >=5',sum(int(r[key+'_depth'])>=5 for r in rows))
    print('deeper, equal, shallower',
          [sum((int(r['mixed_depth'])-int(r['mps_depth']))*direction>0 for r in rows)
           if direction else sum(r['mixed_depth']==r['mps_depth'] for r in rows)
           for direction in (1,0,-1)])


if __name__ == '__main__':
    main()
    judge()
