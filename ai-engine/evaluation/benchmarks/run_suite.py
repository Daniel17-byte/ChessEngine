"""Paired offline benchmark. Run with python -m evaluation.benchmarks.run_suite."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
from pathlib import Path
import random

import chess
import chess.engine
import torch

from core.chess_ai import ChessAI
from models.production_models import DEFAULT_MODEL, MODELS
from evaluation.benchmarks.build_suite import SUITE
from evaluation.benchmarks.compare_search import FLAGS, judge, play
from integrations.stockfish.stockfish_path import stockfish_path


def init(args):
    global bot, settings
    settings = args
    torch.set_num_threads(args.threads)
    bot = ChessAI(model_id=getattr(args, 'model', DEFAULT_MODEL), default_strategy='model', shared_inference=True)
    play(bot, chess.Board(), args, True)


def batch(jobs):
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        engine.configure({'Threads': 1, 'Hash': 32})
        return [run(job, engine) for job in jobs]


def run(job, engine):
    i, case = job
    board = chess.Board(case['fen'])
    rows = {}
    for key in (('off','on') if i % 2 == 0 else ('on','off')):
        random.seed(i)
        rows[key] = play(bot, board.copy(), settings, key == 'on')
    record = judge(engine, board, rows, settings.judge_depth)
    return dict(**record, category=case['category'], solution=case['solution'],
                model=bot.model_id, device=str(bot.device), judge=engine.id['name'], index=i)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', choices=MODELS, default=argparse.SUPPRESS)
    parser.add_argument('--feature', choices=('all', 'TACTICAL', *FLAGS), default='all')
    parser.add_argument('--depth', type=int, default=7)
    parser.add_argument('--seconds', type=float, default=6.)
    parser.add_argument('--judge-depth', type=int, default=16)
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--threads', type=int, default=2)
    parser.add_argument('--output', type=Path, default=Path('outputs/suite.jsonl'))
    args = parser.parse_args()
    if min(args.seconds, args.depth, args.judge_depth, args.workers, args.threads) <= 0:
        parser.error('All numeric settings must be positive')
    cases = json.loads(SUITE.read_text())
    meta = dict(settings=vars(args), sha256=hashlib.sha256(SUITE.read_bytes()).hexdigest())
    header = json.dumps(meta, default=str)
    args.output.parent.mkdir(exist_ok=True, parents=True)
    done = 0
    if args.output.exists():
        lines = args.output.read_text().splitlines()
        if not lines or lines[0] != header:
            parser.error('Settings or dataset changed. Choose a new --output.')
        for i, line in enumerate(lines[1:]):
            record = json.loads(line)
            if record['model'] != getattr(args, 'model', DEFAULT_MODEL):
                parser.error('Model mismatch. Choose a new --output.')
            if i >= len(cases) or record['index'] != i or record['fen'] != cases[i]['fen']:
                parser.error('Invalid checkpoint order')
            done += 1
    with args.output.open('a') as f:
        if not f.tell():
            print(header, file=f, flush=True)
        with ProcessPoolExecutor(args.workers, initializer=init, initargs=(args,)) as pool:
            jobs = list(enumerate(cases[done:], done))
            chunks = (jobs[i:i+5] for i in range(0, len(jobs), 5))
            for results in pool.map(batch, chunks):
                for record in results:
                    print(json.dumps(record), file=f, flush=True)
                    done += 1
                    if done % 25 == 0:
                        print(f'{done}/{len(cases)}', flush=True)
    from evaluation.benchmarks.suite_report import report
    report(args.output)


if __name__ == '__main__':
    main()
