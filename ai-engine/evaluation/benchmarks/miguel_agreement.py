"""Reproducible position sample and Stockfish vs Miguel visit-leader curves."""
import argparse
import csv
import random
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from queue import Queue

import chess
import chess.engine
from config import paths
from integrations.stockfish.stockfish_path import stockfish_path

OUT = paths.OUTPUTS / 'benchmarks' / 'miguel_agreement_games'
REFERENCE = OUT / 'stockfish.csv'


def sample():
    rng = random.Random(190612)
    games, positions = set(), set()
    with (paths.ROOT / 'data/labeled/ultron_81m_shuffled.csv').open() as f:
        rows = csv.DictReader(f)
        import itertools
        pool = list(itertools.islice(rows, 100000))
    rng.shuffle(pool)
    for row in pool:
        fen, game = row['FEN'], row['GameId']
        key = tuple(fen.split()[:4])
        if not game or game.startswith("puz_") or game in games or key in positions:
            continue
        b = chess.Board(fen)
        if (15 <= b.fullmove_number <= 30 and b.occupied.bit_count() >= 14
                and b.is_valid() and not b.is_game_over() and b.legal_moves.count() >= 2):
            games.add(game)
            positions.add(key)
            yield fen, game
            if len(games) == 1000:
                return
    raise ValueError('Insufficient eligible games')


def reference():
    engines = Queue()
    def analyze(item):
        fen, game = item
        engine = engines.get()
        try:
            b = chess.Board(fen)
            info = engine.analyse(b, chess.engine.Limit(time=.2), game=object())
            score = info['score'].pov(b.turn)
            return fen, game, info['pv'][0].uci(), score.score(), score.mate(), info['depth'], info['time']
        finally:
            engines.put(engine)
    with ExitStack() as stack:
        for _ in range(4):
            engine = stack.enter_context(chess.engine.SimpleEngine.popen_uci(stockfish_path()))
            engine.configure({'Threads': 1, 'Hash': 32})
            engines.put(engine)
        print(engine.id)
        tmp = REFERENCE.with_suffix('.tmp')
        with tmp.open('w') as f, ThreadPoolExecutor(4) as executor:
            writer = csv.writer(f)
            writer.writerow('fen game stockfish cp_turn mate_turn depth seconds'.split())
            for i, row in enumerate(executor.map(analyze, sample()), 1):
                writer.writerow(row)
                if i % 100 == 0:
                    print(i, flush=True)
        tmp.replace(REFERENCE)


def measure(m, row, limit):
    b = chess.Board(row['fen'])
    target = b.parse_uci(row['stockfish'])
    m.reset_tree()
    m.clear_cache()
    start = time.perf_counter()
    root = m._acquire_root(b)
    prior = max(root.children, key=lambda n: n.prior).move
    backup = m._backpropagate
    intervals = []
    first_ms = first_visit = None
    active = False
    target_node = next(n for n in root.children if n.move == target)

    def record(node, value):
        nonlocal first_ms, first_visit, active
        backup(node, value)
        n = root.visit_count
        if first_visit is None and target_node.visit_count:
            first_visit = n
        hit = root.best_move_by_visits() == target
        if hit and not active:
            intervals.append([n, limit])
            if first_ms is None:
                first_ms = round(1000 * (time.perf_counter() - start), 2)
        elif active and not hit:
            intervals[-1][1] = n - 1
        active = hit

    m._backpropagate = record
    try:
        done = m._run_simulations(root, b, limit, float('inf'), competitive=True)
    finally:
        del m._backpropagate
    assert done == root.visit_count == limit
    final = root.best_move_by_visits()
    return dict(row, prior=prior.uci(), first_visit=first_visit,
                first_lead=intervals[0][0] if intervals else None, first_ms=first_ms,
                stable_from=intervals[-1][0] if active else None, final=final.uci(),
                intervals=' '.join(f'{a}-{z}' for a,z in intervals),
                total_ms=round(1000 * (time.perf_counter()-start), 2))


def run(limit, threads):
    import torch
    from core.chess_ai import ChessAI
    torch.set_num_threads(threads)
    m = ChessAI(default_strategy='mcts', model_id='miguelV2_best.pth', shared_inference=True).mcts
    m.batch_size = 32
    m.full_search = True
    print(m.device, m.c_puct, flush=True)
    path = OUT / f'visits_{limit}.csv'
    with REFERENCE.open() as f:
        rows = list(csv.DictReader(f))
    previous = []
    if path.exists():
        with path.open() as f:
            previous = list(csv.DictReader(f))
        assert all(r['fen']==rows[i]['fen'] and r['stockfish']==rows[i]['stockfish']
                   for i,r in enumerate(previous))
    with path.open('a') as f:
        writer = None
        for i,row in enumerate(rows[len(previous):],len(previous)+1):
            result = measure(m, row, limit)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=list(result))
                if not previous:
                    writer.writeheader()
            writer.writerow(result)
            f.flush()
            if i % 50 == 0:
                print(i, flush=True)


def report(limit):
    from statistics import median, mean
    with (OUT / f'visits_{limit}.csv').open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len({r['game'] for r in rows}) == 1000
    assert len({tuple(r['fen'].split()[:4]) for r in rows}) == len(rows)
    intervals = [[tuple(map(int, pair.split('-'))) for pair in r['intervals'].split()] for r in rows]
    assert all((r['final']==r['stockfish']) == bool(r['stable_from']) for r in rows)
    print('policy', sum(r['prior']==r['stockfish'] for r in rows))
    print('sims,visited,ever_led,leader,stable')
    for n in sorted({i for i in [1,8,16,32,64,96,128,160,192,224,256,512,1024,limit] if i<=limit}):
        def by(key):
            return sum(bool(r[key]) and int(r[key])<=n for r in rows)
        print(n,by('first_visit'),by('first_lead'),sum(any(a<=n<=z for a,z in line) for line in intervals),by('stable_from'))
    for key in ('first_visit','first_lead','stable_from','first_ms','total_ms'):
        values=sorted(float(r[key]) for r in rows if r[key])
        if values:
            print(key,'n,median,mean,p90',len(values),median(values),round(mean(values),2),values[int(.9*len(values))])
    print('policy missed',sum(r['prior']!=r['stockfish'] for r in rows))
    print('recovered',sum(r['prior']!=r['stockfish']==r['final'] for r in rows))
    print('lost',sum(r['prior']==r['stockfish']!=r['final'] for r in rows))
    for label,check in [('balanced',lambda r:r['cp_turn'] and abs(int(r['cp_turn']))<=100),
                        ('mate',lambda r:r['mate_turn'])]:
        part=[r for r in rows if check(r)]
        print(label,len(part),sum(r['stockfish']==r['prior'] for r in part),sum(r['stockfish']==r['final'] for r in part))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--simulations', type=int, default=256)
    parser.add_argument('--threads', type=int, default=4)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if not REFERENCE.exists():
        reference()
    run(args.simulations, args.threads)
    report(args.simulations)
