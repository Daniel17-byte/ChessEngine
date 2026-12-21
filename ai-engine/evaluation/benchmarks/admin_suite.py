"""Fixed position suites for the supervised admin worker."""
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time
from collections import defaultdict
from statistics import mean

from models.production_models import model_path
from evaluation.benchmarks import postgame, diagnostics
from runtime.job_supervisor import atomic_json

ROOT = Path(__file__).parent
KIND = 'positions-v1'
SIZES = {'ponder': 24, 'regression': 20, 'middle': 1000, 'overall': 1610, 'conversion': 8, 'quick': 25, 'critical': 61, 'clocks': 29, 'standard': 500, 'full': 590}


def settings(data):
    config = {}
    for key, options in [('suite', (*SIZES, 'recent')), ('mode', ('policy', 'model', 'hybrid', 'mcts')),
                         ('depth', (3, 5, 7)), ('milliseconds', (150, 500, 1000, 2000, 4000)),
                         ('simulations', (32, 96, 256, 512, 2048, 12000)), ('judge', (10, 14, 18))]:
        value = data.get(key)
        if type(value) not in (int, str) or value not in options:
            raise ValueError(f'Invalid {key}')
        config[key] = value
    model_path(data.get('model') if isinstance(data.get('model'), str) else '')
    config['model'] = data['model']
    if config['suite'] == 'ponder' and config['mode'] != 'mcts':
        raise ValueError('Ponder suite requires MCTS')
    if config['suite'] == 'recent':
        rows = postgame.snapshot()
        if not rows:
            raise ValueError('No verified Lichess mistakes yet')
        config.update(total=len(rows), snapshot=postgame.fingerprint(rows))
    else:
        config['total'] = SIZES[config['suite']]
    return config


def positions(suite, recent=()):
    import chess
    from evaluation.benchmarks.replay_mistakes import cases
    if suite == 'ponder':
        for item in json.loads((ROOT/'ponder.json').read_text()):
            board = chess.Board()
            for uci in item['moves'].split():
                board.push_uci(uci)
            board.push_uci(item['reply'])
            yield 'ponder', board, None, None, None
    if suite == 'overall':
        for part in ('regression', 'full', 'middle'):
            yield from positions(part)
    if suite == 'middle':
        for fen in json.loads((ROOT/'middle1000.json').read_text()):
            yield 'middlegame', chess.Board(fen), None, None, None
    if suite == 'regression':
        for item in json.loads((ROOT/'regression.json').read_text()):
            yield item['category'], chess.Board(item['fen']), item.get('solution'), None, None
    if suite == 'recent':
        for row in recent:
            board = chess.Board(row['fen'])
            for move in row['moves'].split():
                board.push_uci(move)
            yield row['category'], board, row['solution'], row['original'], None
    if suite == 'conversion':
        for item in json.loads((ROOT/'conversion.json').read_text()):
            yield item['category'], chess.Board(item['fen']), item.get('solution'), None, None
    if suite in ('quick', 'standard', 'full'):
        counts = defaultdict(int)
        for item in json.loads((ROOT/'search_500.json').read_text()):
            category = item['category']
            counts[category] += 1
            if suite != 'quick' or counts[category] <= 5:
                yield category, chess.Board(item['fen']), item['solution'], None, None
    if suite in ('critical', 'full'):
        for item in json.loads((ROOT/'critical.json').read_text()):
            yield item['category'], chess.Board(item['fen']), item['solution'], None, None
    if suite in ('clocks', 'full'):
        clocks = json.loads((ROOT/'review_clocks.json').read_text())
        for game, board, old, target in cases(ROOT/'mistakes.json'):
            state, extra = clocks[f'{game}/{board.ply()+1}']
            yield 'Lichess', board, target.uci(), old.uci(), (state, extra)


def aggregate(rows):
    if not rows:
        return {'done': 0}
    times = sorted(r['ms'] for r in rows)
    return dict(**diagnostics.metrics(rows), done=len(rows), acpl=round(mean(r['loss'] for r in rows), 2),
                best=round(100*mean(r['best'] == r['move'] for r in rows), 2),
                blunders=sum(r['loss'] >= 200 for r in rows),
                meanMs=round(mean(times), 1), p95=times[math.ceil(.95*len(times))-1],
                over=sum(r['ms'] > r['budget'] for r in rows),
                solved=sum(r['solution'] == r['move'] for r in rows),
                targets=sum(bool(r['solution']) for r in rows),
                violations=sum(r.get('violation', False) for r in rows),
                repeated=sum(r['original'] == r['move'] for r in rows),
                missedMate=sum(r['missedMate'] for r in rows),
                nodes=sum(r['nodes'] for r in rows), simulations=sum(r['simulations'] for r in rows))


def summary(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row['category']].append(row)
    return dict(**aggregate(rows), categories={k: aggregate(v) for k, v in groups.items()})


def evaluate(bot, engine, config, case):
    import chess.engine
    from integrations.lichess.lichess_bot import choose_move, clock_limits
    category, board, target, original, clocks = case
    mode, depth, sims = config['mode'], config['depth'], config['simulations']
    normal, maximum = None, config['milliseconds']/1000
    if clocks:
        state, extra = clocks
        normal, maximum, depth, sims = clock_limits(state, board.turn, config['depth'], sims, mode, extra, board=board)
    bot.mcts.clock_ms = state.get('wtime' if board.turn else 'btime') if clocks else None
    bot.mcts.last_review = {}
    bot.mcts.last_exploration = {}
    bot.mcts.last_table_hits = 0
    bot.mcts.last_locked = False
    bot.mcts.reset_tree()
    bot.mcts._cache.clear()
    bot._recent_predictions.clear()
    bot.last_search = {}
    bot.last_iterations = []
    bot.last_depth = bot.mcts.last_simulations = 0
    ponder_data = {}
    ready = None
    if category == 'ponder' and mode != 'policy':
        from integrations.lichess.lichess_bot import Runner, Ponder
        prior = board.copy()
        reply = prior.pop()
        task = Ponder(Runner(None, bot, 'offline', strategy=mode), prior, 7, depth, sims)
        started = time.monotonic()
        task.run()
        policy, prepared = task.forecast()
        ponder_data = dict(ponderMs=round((time.monotonic()-started)*1000),
                           predicted=reply in policy[:1], prepared=reply in prepared,
                           lines=len(prepared), actualReply=reply.uci())
    start = time.monotonic()
    if ponder_data:
        ready = task.consume(board, depth, sims)
        ponder_data.update(reused=len(bot.mcts._cache), instant=ready is not None)
    if ready is not None:
        move = ready
    elif mode == 'policy':
        move = bot.select_move(board, 'pure_model')
    else:
        move = choose_move(bot, board, mode, sims, deadline=start+maximum, depth=depth,
                           soft_deadline=start+normal if normal else None, extend=depth > config['depth'])
    if ponder_data and mode == 'mcts':
        ponder_data['treeVisits'] = bot.mcts.last_reused if ready is None else 0
    elapsed = round(1000*(time.monotonic()-start), 2)
    if move not in board.legal_moves:
        raise ValueError('Illegal benchmark move')
    limit = chess.engine.Limit(depth=config['judge'])
    info = engine.analyse(board, limit, game=object())
    best = info['pv'][0]
    chosen = info if best == move else engine.analyse(board, limit, root_moves=[move])
    top, actual = [v['score'].pov(board.turn) for v in (info, chosen)]
    def cp(score):
        return max(-1000, min(1000, score.score(mate_score=10000)))
    measured = task.results[reply][1][2] if ready is not None else bot
    extra = diagnostics.telemetry(measured) if mode == 'mcts' else {}
    extra.update(ponder_data)
    return dict(**extra, allowedMate=(actual.mate() or 0)<0 and (top.mate() or 0)>=0,
                lostWin=cp(top)>=200 and cp(actual)<=50,
                missedCapture=board.is_capture(best) and cp(top)-cp(actual)>=100,
                category=category, fen=board.fen(), move=move.uci(), best=best.uci(), original=original,
                solution=target, loss=max(0, cp(top)-cp(actual)), score=str(actual), bestScore=str(top),
                missedMate=(top.mate() or 0)>0 and (actual.mate() or 0)<=0,
                ms=elapsed, budget=round(maximum*1000), depth=bot.last_depth,
                iterations=getattr(bot, 'last_iterations', []),
                nodes=bot.last_search.get('nodes', 0), simulations=0 if ready else bot.mcts.last_simulations,
                clocks=clocks[0] if clocks else None)


def run(directory):
    os.environ['CHESS_INFERENCE_DEVICE'] = 'cpu'
    import torch
    import chess.engine
    from core.chess_ai import ChessAI
    from integrations.stockfish.stockfish_path import stockfish_path
    torch.set_num_threads(2)
    saved = json.loads((directory/'run.json').read_text())['config']
    recent = []
    if saved['suite'] == 'recent':
        recent = json.loads((directory/'positions.json').read_text())
        if postgame.fingerprint(recent) != saved['snapshot']:
            raise ValueError('Position snapshot mismatch')
        config = saved
    else:
        config = settings(saved)
    bot = ChessAI(default_strategy='model', shared_inference=True, model_id=config['model'])
    bot.opening_config = ('off', 8)
    if config['mode'] == 'mcts':
        bot.mcts.batch_size = 32
        digest_version = b'competitive-mcts-batch32'
    else:
        digest_version = b''
    rows = []
    items = list(positions(config['suite'], recent))
    if len(items) != config['total']:
        raise ValueError('Incomplete suite')
    digest = hashlib.sha256(digest_version)
    checks = {}
    if recent:
        digest.update(config["snapshot"].encode())
    if config['suite'] == 'ponder':
        digest.update((ROOT/'ponder.json').read_bytes())
    if config['suite'] in ('middle', 'overall'):
        digest.update((ROOT/'middle1000.json').read_bytes())
    if config['suite'] in ('conversion', 'regression', 'overall'):
        content = (ROOT/('conversion.json' if config['suite']=='conversion' else 'regression.json')).read_bytes()
        digest.update(content)
        checks = {r['fen']: r for r in json.loads(content)}
    for name in ('search_500.json', 'critical.json', 'review_clocks.json', 'mistakes.json'):
        digest.update((ROOT/name).read_bytes())
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        engine.configure({'Threads': 1, 'Hash': 32})
        meta = dict(judgeName=engine.id['name'], suiteHash=digest.hexdigest(),
                    weights=hashlib.sha256(model_path(config['model']).read_bytes()).hexdigest())
        for item in items:
            rows.append(evaluate(bot, engine, config, item))
            if recent:
                source = recent[len(rows)-1]
                rows[-1].update(game=source['game'], ply=source['ply'])
            if checks and len(rows) <= len(checks):
                row = rows[-1]
                rule = checks[row['fen']]
                if rule.get('game'):
                    row.update(game=rule['game'], ply=item[1].ply()+1)
                row['violation'] = (row['move'] in rule.get('avoid', [])
                                    or row['move'] != rule.get('solution', row['move']))
            if len(rows) == len(items):
                paired = diagnostics.previous_comparison(directory, config, meta, rows)
                if paired:
                    meta['paired'] = paired
            if len(rows) == 1 or len(rows) % 5 == 0 or len(rows) == len(items) or item[-1]:
                atomic_json(directory/'report.json', dict(config=config, cases=rows, summary={**summary(rows), **meta}))


if __name__ == '__main__':
    run(Path(sys.argv[1]))
