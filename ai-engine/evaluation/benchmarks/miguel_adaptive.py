"""Paired raw MCTS ablation on a deterministic sample outside the follow-up cohort."""
import csv
import random
import time
import chess
import torch
from core.chess_ai import ChessAI
from evaluation.benchmarks.miguel_followup import OUT, TRACE, read


def main():
    torch.set_num_threads(4)
    m = ChessAI(default_strategy='mcts', model_id='miguelV2_best.pth', shared_inference=True).mcts
    m.batch_size = 32
    m.full_search = True
    excluded = {r['game'] for r in read(TRACE)}
    rows = random.Random(1703).sample([r for r in read(OUT/'visits_256.csv') if r['game'] not in excluded], 120)
    path = OUT/'adaptive_256.csv'
    existing = read(path) if path.exists() else []
    assert [r['game'] for r in existing] == [r['game'] for r in rows[:len(existing)]]
    with path.open('a') as f:
        writer = None
        for i,row in enumerate(rows[len(existing):], len(existing)):
            b = chess.Board(row['fen'])
            result = dict(game=row['game'],fen=row['fen'],stockfish=row['stockfish'],baseline=row['final'])
            for dynamic in (False,True):
                m.dynamic_batches = dynamic
                m.reset_tree()
                m.clear_cache()
                start = time.monotonic()
                root = m._acquire_root(b)
                m._run_simulations(root,b,256,float('inf'),competitive=True)
                name = 'ramp' if dynamic else 'fixed'
                result[name] = root.best_move_by_visits().uci()
                result[name+'_ms'] = round((time.monotonic()-start)*1000,1)
                result[name+'_q_batches'] = m.last_q_batches
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=list(result))
                if not existing:
                    writer.writeheader()
            writer.writerow(result)
            f.flush()
            if (i+1)%20==0:
                print(i+1,flush=True)
    data = read(path)
    for name in ('baseline','fixed','ramp'):
        print(name,sum(r[name]==r['stockfish'] for r in data))


def compare_disagreements():
    from evaluation.benchmarks.miguel_followup import trace, append_rows
    torch.set_num_threads(4)
    m = ChessAI(default_strategy='mcts',model_id='miguelV2_best.pth',shared_inference=True).mcts
    m.batch_size = 32
    m.full_search = True
    baseline = {r['game']:r for r in read(TRACE) if r['group']=='dropped' and
                float(r['sf_q_256']) > float(r['leader_q_256'])}
    rows = [r for r in read(OUT/'visits_256.csv') if r['game'] in baseline]
    path = OUT/'adaptive_1024.csv'
    append_rows(path,rows,lambda r:trace(m,r))
    data = read(path)
    for step in (256,512,1024):
        key = f'move_{step}'
        print(step, sum(r[key]==r['stockfish'] for r in baseline.values()),
              sum(r[key]==r['stockfish'] for r in data),
              sum(r[key]!=baseline[r['game']][key] for r in data))


if __name__ == '__main__':
    main()
    compare_disagreements()
