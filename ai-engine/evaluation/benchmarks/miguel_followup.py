"""Follow the original visit leaders at completed batches, without changing search policy."""
import csv
import random
import chess
import chess.engine
from evaluation.benchmarks.miguel_agreement import OUT, stockfish_path

TRACE = OUT/'leader_trace.csv'
JUDGED = OUT/'leader_analysis.csv'
STEPS = (256, 512, 1024)


def read(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def cohort():
    rows = read(OUT/'visits_256.csv')
    dropped = [r for r in rows if r['first_lead'] and not r['stable_from']]
    controls = random.Random(190612).sample([r for r in rows if r['stable_from']], 60)
    return dropped + controls


def trace(m, row):
    b = chess.Board(row['fen'])
    m.reset_tree()
    m.clear_cache()
    root = m._acquire_root(b)
    sf = next(n for n in root.children if n.move.uci() == row['stockfish'])
    out = dict(game=row['game'], fen=row['fen'], stockfish=row['stockfish'],
               group='control' if row['stable_from'] else 'dropped',
               prior=row['prior'], baseline=row['final'], first=row['first_lead'],
               last_lead=int(row['intervals'].split('-')[-1]), prior_sf=round(sf.prior,6),
               won_batch=0, strict_batch=0, strict_visit=0, last_strict=0)
    def batch(node):
        if node.visit_count <= 256:
            if node.best_move_by_visits() == sf.move:
                out['won_batch'] += 1
            if sf.visit_count > max(n.visit_count for n in node.children if n != sf):
                out['strict_batch'] += 1
                out['last_strict'] = node.visit_count
    backup = m._backpropagate
    def record(node, value):
        backup(node,value)
        if root.visit_count <= 256 and sf.visit_count > max(n.visit_count for n in root.children if n != sf):
            out['strict_visit'] += 1
    m._backpropagate = record
    try:
        for step in STEPS:
            m._run_simulations(root,b,step-root.visit_count,float('inf'),competitive=True,on_batch=batch)
            assert root.visit_count == step
            best = max(root.children,key=lambda n:n.visit_count)
            out[f'move_{step}'] = best.move.uci()
            for name, child in [('leader',best),('sf',sf)]:
                out[f'{name}_n_{step}'] = child.visit_count
                out[f'{name}_q_{step}'] = round(child.q_value,6)
    finally:
        del m._backpropagate
    return out


def append_rows(path, rows, transform):
    done = {r['game'] for r in read(path)} if path.exists() else set()
    with path.open('a') as f:
        writer = None
        for row in rows:
            if row['game'] in done:
                continue
            result = transform(row)
            if writer is None:
                writer = csv.DictWriter(f, fieldnames=list(result))
                if not done:
                    writer.writeheader()
            writer.writerow(result)
            f.flush()
            done.add(row['game'])
            if len(done)%10 == 0:
                print(path.name,len(done),flush=True)


def run():
    import torch
    from core.chess_ai import ChessAI
    torch.set_num_threads(4)
    m = ChessAI(default_strategy='mcts',model_id='miguelV2_best.pth',shared_inference=True).mcts
    m.batch_size = 32
    m.full_search = True
    append_rows(TRACE, cohort(), lambda row:trace(m,row))




def judge(engine,row):
    b = chess.Board(row['fen'])
    names = ('stockfish','move_256','move_512','move_1024')
    candidates = list(dict.fromkeys(b.parse_uci(row[name]) for name in names))
    lines = engine.analyse(b, chess.engine.Limit(time=.2), game=object(),
                           root_moves=candidates, multipv=len(candidates))
    scores = {a['pv'][0].uci():a['score'].pov(b.turn) for a in lines}
    for name in names:
        score = scores[row[name]]
        row['cp_'+name] = score.score()
        row['mate_'+name] = score.mate()
    return row


def analyze(rows):
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        engine.configure({'Threads':1,'Hash':32})
        append_rows(JUDGED,rows,lambda row:judge(engine,row))


def summarize(rows):
    from statistics import median
    print('Baseline changes',sum(r['move_256'] != r['baseline'] for r in rows))
    for group in ('dropped','control'):
        subset = [r for r in rows if r['group']==group]
        print(group, len(subset))
        if not subset:
            continue
        if group == 'dropped':
            for key in ('strict_visit','won_batch','strict_batch'):
                print(key,sum(int(r[key])>0 for r in subset))
            for condition in (True,False):
                part = [r for r in subset if (float(r['sf_q_256'])>float(r['leader_q_256']))==condition]
                print('higher Q',condition,len(part),sum(r['stockfish']==r['move_1024'] for r in part))
        comparable = [r for r in subset if r['cp_stockfish'] and all(r[f'cp_move_{s}'] for s in STEPS)]
        print('comparable',len(comparable))
        for step in STEPS:
            hits = sum(r['stockfish']==r[f'move_{step}'] for r in subset)
            gaps = [int(r['cp_stockfish'])-int(r[f'cp_move_{step}']) for r in comparable]
            print(step,'exact',hits,'median gap',median(gaps) if gaps else None,
                  'within 20 or better',sum(g<=20 for g in gaps),'100+ behind',sum(g>=100 for g in gaps))


if __name__ == '__main__':
    run()
    analyze(read(TRACE))
    summarize(read(JUDGED))
