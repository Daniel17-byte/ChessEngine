"""Authenticated rated games. One SQLite transaction owns clocks, moves and results."""
import base64
import hmac
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import chess
from flask import abort, current_app, jsonify, request

from config import paths
from core.glicko import INITIAL, update

CLOCKS = {'bullet': 60, 'blitz': 300, 'rapid': 900, 'classical': 3600}
POOLS = (*CLOCKS, 'puzzles')
SCHEMA = """
CREATE TABLE IF NOT EXISTS players(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ratings(player TEXT, pool TEXT, rating REAL, rd REAL, sigma REAL,
 PRIMARY KEY(player,pool));
CREATE TABLE IF NOT EXISTS history(player TEXT, pool TEXT, event TEXT, color TEXT, score REAL,
 rating REAL, created INTEGER, PRIMARY KEY(player,pool,event));
CREATE TABLE IF NOT EXISTS invites(sender TEXT, target TEXT, kind TEXT, created INTEGER,
 PRIMARY KEY(sender,target,kind));
CREATE TABLE IF NOT EXISTS friends(a TEXT,b TEXT,PRIMARY KEY(a,b));
CREATE TABLE IF NOT EXISTS games(id TEXT PRIMARY KEY, white TEXT, black TEXT, pool TEXT,
 moves TEXT, w REAL,b REAL, since REAL, result TEXT);
CREATE INDEX IF NOT EXISTS open_games ON games(result);
CREATE INDEX IF NOT EXISTS player_history ON history(player,pool,created);
"""


def identity():
    try:
        value, signature = request.headers.get('X-Progress-Identity', '').rsplit('.', 1)
        uid, name, issued = value.split('.')
        secret = current_app.config['PROGRESS_SECRET']
        if len(secret) < 32 or abs(time.time() - int(issued)/1000) > 30:
            return None
        if hmac.compare_digest(hmac.digest(secret, value.encode(), 'sha256').hex(), signature):
            return uid, base64.urlsafe_b64decode(name).decode()
    except (ValueError, TypeError, OverflowError):
        pass
    return None


@contextmanager
def transaction(actor=None):
    db = sqlite3.connect(current_app.config['PROGRESS_DB'], timeout=5)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            if actor:
                db.execute('INSERT INTO players VALUES(?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name', actor)
            yield db
    finally:
        db.close()


def rating(db, player, pool):
    row = db.execute('SELECT rating,rd,sigma FROM ratings WHERE player=? AND pool=?',(player,pool)).fetchone()
    return tuple(row) if row else INITIAL


def record(db, player, pool, event, color, score, opponent):
    new = update(rating(db, player, pool), [(*opponent[:2], score)])
    inserted = db.execute('INSERT OR IGNORE INTO history VALUES(?,?,?,?,?,?,?)',
                          (player,pool,event,color,score,new[0],time.time_ns())).rowcount
    if inserted:
        db.execute('INSERT OR REPLACE INTO ratings VALUES(?,?,?,?,?)',(player,pool,*new))
    return bool(inserted)


def puzzle_result(state, score):
    actor = state.get('actor')
    if not actor or state.get('rated'):
        return
    row = state['row']
    with transaction(actor) as db:
        record(db, actor[0], 'puzzles', row['PuzzleId'], state['color'], score, (int(row['Rating']), 80))
    state['rated'] = True


def board_of(game):
    board = chess.Board()
    for move in game['moves'].split():
        board.push_uci(move)
    return board


def finish(db, game, result, clock=None):
    if not db.execute('UPDATE games SET result=? WHERE id=? AND result IS NULL',(result,game['id'])).rowcount:
        return
    if clock:
        side, seconds = clock
        db.execute(f'UPDATE games SET {side}=? WHERE id=?',(seconds,game['id']))
    pool = game['pool']
    white, black = game['white'], game['black']
    old_white, old_black = rating(db,white,pool), rating(db,black,pool)
    score = {'1-0':1.,'0-1':0.,'1/2-1/2':.5}[result]
    record(db,white,pool,game['id'],'white',score,old_black)
    record(db,black,pool,game['id'],'black',1-score,old_white)


def remaining(game, now):
    turn = 'b' if len(game['moves'].split()) % 2 else 'w'
    return turn, game[turn] - max(0, now-game['since'])


def expire(db, now):
    for game in db.execute('SELECT * FROM games WHERE result IS NULL AND since+min(w,b)<=?', (now,)).fetchall():
        turn, left = remaining(game, now)
        if left <= 0:
            draw = board_of(game).has_insufficient_material(turn=='b')
            finish(db,game,'1/2-1/2' if draw else ('0-1' if turn=='w' else '1-0'),(turn,0))


def active(db, uid):
    return db.execute('SELECT * FROM games WHERE result IS NULL AND (white=? OR black=?)',(uid,uid)).fetchone()


def action(db, uid, data, now):
    kind, target = data.get('action'), data.get('target')
    if kind in ('move','resign'):
        game = active(db,uid)
        if not game or game['id'] != data.get('id'):
            abort(409)
        if kind == 'resign':
            finish(db,game,'0-1' if uid==game['white'] else '1-0',remaining(game,now))
            return
        turn,left = remaining(game,now)
        board = board_of(game)
        if uid != game['white' if board.turn else 'black'] or data.get('ply') != board.ply():
            abort(409)
        try:
            move = board.parse_uci(str(data.get('move')))
            if not move:
                abort(400)
        except ValueError:
            abort(400)
        board.push(move)
        db.execute(f'UPDATE games SET moves=?,{turn}=?,since=? WHERE id=?',
                   ((game['moves']+' '+move.uci()).strip(),left,now,game['id']))
        result = board.result()
        if result != '*':
            finish(db,game,result)
        return
    if not isinstance(target,str) or uid==target or not db.execute('SELECT 1 FROM players WHERE id=?',(target,)).fetchone():
        abort(400)
    pair = sorted((uid,target))
    if kind == 'remove':
        db.execute('DELETE FROM friends WHERE a=? AND b=?',pair)
        return
    pool = data.get('pool')
    if pool not in (*CLOCKS,'friend'):
        abort(400)
    if kind == 'invite':
        if pool!='friend' and active(db,uid):
            abort(409)
        if pool=='friend' and db.execute('SELECT 1 FROM friends WHERE a=? AND b=?',pair).fetchone():
            abort(409)
        db.execute('INSERT OR IGNORE INTO invites VALUES(?,?,?,?)',(uid,target,pool,int(now)))
        return
    if kind not in ('accept','decline','cancel'):
        abort(400)
    sender, recipient = (uid,target) if kind=='cancel' else (target,uid)
    if not db.execute('DELETE FROM invites WHERE sender=? AND target=? AND kind=?',(sender,recipient,pool)).rowcount:
        abort(409)
    if kind!='accept':
        return
    if pool=='friend':
        db.execute('INSERT OR IGNORE INTO friends VALUES(?,?)',pair)
        db.execute('DELETE FROM invites WHERE sender=? AND target=? AND kind=?',(uid,target,pool))
    else:
        if active(db,uid) or active(db,target):
            abort(409)
        if secrets.randbits(1):
            pair.reverse()
        db.execute('INSERT INTO games VALUES(?,?,?,?,?,?,?,?,NULL)',
                   (secrets.token_hex(16),*pair,pool,'',CLOCKS[pool],CLOCKS[pool],now))
        db.execute("DELETE FROM invites WHERE kind!='friend' AND (sender IN (?,?) OR target IN (?,?))",pair+pair)


def profile(db, player, pool):
    rows = db.execute('SELECT color,score,rating,created FROM history WHERE player=? AND pool=? ORDER BY created',
                      (player,pool)).fetchall()
    counts = {c:[0,0,0] for c in ('white','black')}
    streak = best = 0
    for row in rows:
        counts[row['color']][int(2-2*row['score'])] += 1
        streak = streak+1 if row['score']==1 else 0
        best = max(best,streak)
    badges = [title for earned,title in [
        (len(rows)>=1,'Debut'),(best>=1,'Prima victorie'),(best>=3,'3 la rând'),
        (len(rows)>=10,'10 rezultate'),(all(x[0] for x in counts.values()),'Victorii cu ambele culori'),
        (any(r['rating']>=1800 for r in rows),'1800+')] if earned]
    value,rd,_ = rating(db,player,pool)
    return dict(peak=round(max((r['rating'] for r in rows),default=1500)),rating=round(value),rd=round(rd),games=len(rows),colors=counts,streak=streak,
                best=best,badges=badges,history=[dict(rating=round(r['rating']),time=r['created']//1000000) for r in rows[-100:]])


def register_progress(app):
    key = Path(os.getenv('CHESS_PROGRESS_KEY', paths.ROOT.parent/'.progress-key'))
    app.config['PROGRESS_SECRET'] = key.read_bytes().strip() if key.exists() else b''
    path = Path(os.getenv('CHESS_PROGRESS_DB', paths.OUTPUTS/'progress'/'ratings.db'))
    path.parent.mkdir(parents=True,exist_ok=True)
    app.config['PROGRESS_DB'] = str(path)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
    db.close()

    @app.route('/api/game/progress/state',methods=['GET','POST'])
    def progress():
        actor = identity()
        uid = actor[0] if actor else None
        pool = request.args.get('pool','blitz')
        if pool not in POOLS:
            abort(400)
        data = request.get_json(silent=True) if request.method=='POST' else None
        if request.method=='POST':
            if not actor:
                abort(401)
            if not isinstance(data,dict):
                abort(400)
        with transaction(actor) as db:
            now = time.time()
            expire(db,now)
            db.execute("DELETE FROM invites WHERE kind!='friend' AND created<?",(now-300,))
            if data is not None:
                # A rejected late move must not roll back an already expired clock.
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                now = time.time()
                expire(db,now)
                action(db,uid,data,now)
            selected = request.args.get('player') or uid
            names = dict(db.execute('SELECT id,name FROM players'))
            leaders = [dict(id=r[0],name=names[r[0]],rating=round(r[1])) for r in db.execute(
                'SELECT player,rating FROM ratings WHERE pool=? ORDER BY rating DESC, player LIMIT 100',(pool,))]
            result = dict(me=uid,players=names,leaders=leaders,profile=profile(db,selected,pool) if selected in names else None)
            if uid:
                result['friends'] = [b if a==uid else a for a,b in db.execute('SELECT a,b FROM friends WHERE a=? OR b=?',(uid,uid))]
                result['invites'] = [dict(r) for r in db.execute('SELECT * FROM invites WHERE sender=? OR target=?',(uid,uid))]
                game = db.execute('SELECT * FROM games WHERE white=? OR black=? ORDER BY rowid DESC LIMIT 1',(uid,uid)).fetchone()
                if game:
                    board = board_of(game)
                    view = dict(game)
                    if not game['result']:
                        turn,left = remaining(game,now)
                        view[turn] = max(0,left)
                    view.update(fen=board.fen(),ply=board.ply(),last=board.peek().uci() if board.ply() else None)
                    result['game'] = view
            response = jsonify(result)
            response.headers['Cache-Control']='no-store'
            return response
