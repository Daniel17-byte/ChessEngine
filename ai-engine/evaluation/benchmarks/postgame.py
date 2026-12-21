"""Review completed Lichess games only. No engine output enters live play."""
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import chess
from config import paths
from integrations.lichess.positions import initial_board
from runtime.job_supervisor import atomic_json

ROOT = paths.OUTPUTS / 'lichess_reviews'
LOG = logging.getLogger(__name__)
_lock = threading.Lock()
_worker = None


def review(engine, game):
    import chess.engine
    board = initial_board(game['fen'], game.get('variant'))
    if board.chess960:
        game = dict(game, variant='chess960')
    mistakes = []
    count = 0
    for uci in game['moves'].split():
        move = board.parse_uci(uci)
        if board.turn == game['white']:
            count += 1
            for depth in (12, 16):
                limit = chess.engine.Limit(depth=depth)
                if depth == 12:
                    first = engine.analyse(board, limit, game=object())
                    best = first['pv'][0]
                    if best == move:
                        break
                    actual = engine.analyse(board, limit, root_moves=[move])
                else:
                    # Re-evaluate the pair at equal depth before recording a miss.
                    lines = engine.analyse(board, limit, game=object(), multipv=2, root_moves=[move, best])
                    first, actual = lines
                    if first['pv'][0] == move:
                        break
                top, played = (v['score'].pov(board.turn) for v in (first, actual))
                loss = max(0, top.score(mate_score=10000) - played.score(mate_score=10000))
                missed = (top.mate() or 0) > 0 and (played.mate() or 0) <= 0
                if not missed and loss < (75 if depth == 12 else 100):
                    break
                if depth == 16:
                    mistakes.append(dict(ply=board.ply()+1, original=uci, solution=best.uci(),
                        category='missedMate' if missed else 'blunder' if loss >= 200 else 'mistake',
                        score=str(played), bestScore=str(top)))
        board.push(move)
    return dict(**game, decisions=count, mistakes=mistakes)


def snapshot():
    """Most recent 100 distinct errors, retaining game history for repetition."""
    rows, seen = [], set()
    for file in sorted(ROOT.glob('*.json'), key=lambda p: p.stat().st_mtime_ns, reverse=True):
        try:
            game = json.loads(file.read_text())
            # The recent benchmark uses standard chess move encoding.
            if game.get('variant') == 'chess960':
                continue
            for item in game['mistakes']:
                prefix = game['moves'].split()[:item['ply'] - chess.Board(game['fen']).ply() - 1]
                key = (game['fen'], ' '.join(prefix))
                if key not in seen:
                    rows.append(dict(**item, game=game['id'], fen=key[0], moves=key[1]))
                    seen.add(key)
                if len(rows) == 100:
                    return rows
        except (ValueError, KeyError, OSError):
            continue
    return rows


def fingerprint(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def enqueue(game_id, initial, state, white, variant=None):
    global _worker
    if (white is None or not state.get('moves') or state.get('status') in ('aborted', 'noStart')
            or not re.fullmatch('[a-zA-Z0-9]{8}', game_id)):
        return
    try:
        job = ROOT/'pending'/f'{game_id}.json'
        job.parent.mkdir(parents=True, exist_ok=True)
        if not (ROOT/job.name).exists():
            atomic_json(job, dict(id=game_id, fen=chess.STARTING_FEN if initial == 'startpos' else initial,
                                  moves=state['moves'], white=white, variant=variant))
        with _lock:
            if _worker is None or not _worker.is_alive():
                _worker = threading.Thread(target=_drain, daemon=True, name='postgame')
                _worker.start()
    except OSError:
        LOG.exception('Could not queue postgame review')


def _drain():
    global _worker
    attempted = set()
    while True:
        with _lock:
            job = next((p for p in (ROOT/'pending').glob('*.json') if p not in attempted), None)
            if job is None:
                _worker = None
                return
            attempted.add(job)
        try:
            subprocess.run([sys.executable, '-m', 'evaluation.benchmarks.postgame', str(job)],
                           cwd=paths.ROOT, check=True, timeout=600)
        except (OSError, subprocess.SubprocessError):
            LOG.exception('Review pending for %s', job.stem)


def process(job):
    import chess.engine
    from integrations.stockfish.stockfish_path import stockfish_path
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    # Reject malformed histories before launching a potentially expensive
    # analysis. Keep the original file for inspection outside the retry queue.
    try:
        game = json.loads(job.read_text())
        board = initial_board(game['fen'], game.get('variant'))
        if not board.is_valid() or not isinstance(game['moves'], str) or type(game['white']) is not bool:
            raise ValueError('Invalid initial position, moves or color')
        for uci in game['moves'].split():
            if not board.push_uci(uci):
                raise ValueError('Unexpected null move')
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        rejected = ROOT / 'invalid'
        rejected.mkdir(parents=True, exist_ok=True)
        job.replace(rejected / job.name)
        LOG.warning('Invalid postgame history %s saved for inspection: %s', job.stem, exc)
        return
    with chess.engine.SimpleEngine.popen_uci(stockfish_path()) as engine:
        engine.configure({'Threads': 1, 'Hash': 32})
        result = review(engine, game)
        result['judge'] = engine.id['name']
    atomic_json(ROOT/job.name, result)
    job.unlink()
    print(f"Postgame {job.stem}: {len(result['mistakes'])} misses / {result['decisions']} decisions", flush=True)


if __name__ == '__main__':
    process(Path(sys.argv[1]))
