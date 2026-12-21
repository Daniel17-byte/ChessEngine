"""Rating-relative selection and durable, account-specific Lichess history."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import random
import sqlite3
import tempfile
import threading
import time
from integrations.lichess.style import summarize

MIN_OUTGOING_RATING = 2001
ELITE_RATING = 2500
MAX_UNANSWERED = 3
BLOCKED = """
    SELECT opponent FROM challenges GROUP BY opponent
    HAVING sum(status IN ('declined','expired')) >= ? AND sum(status='accepted') = 0
"""
COOLDOWN = 12 * 3600


def weights(results):
    if len(results) >= 5:
        score = sum(results) / len(results)
        if score >= .65:
            return (10, 15, 30, 35, 10)
        if score <= .35:
            return (10, 50, 25, 12, 3)
    return (10, 30, 35, 20, 5)


def select(users, account, rating, speed, history, results, now, rng=random, *, prefer_elite=None, blocked=()):
    groups = [[] for _ in range(5)]
    seen = set()
    unavailable = low = excluded = cooling = 0
    earliest = None
    floor = max(MIN_OUTGOING_RATING, rating - 200)
    for user in users:
        name = (user.get('id') or user.get('username') or '').lower()
        if not name or name == account or name in seen:
            continue
        seen.add(name)
        if user.get('disabled') or user.get('playing'):
            unavailable += 1
            continue
        strength = user.get('perfs', {}).get(speed, {}).get('rating')
        if type(strength) is not int or strength < floor:
            low += 1
            continue
        if name in blocked:
            excluded += 1
            continue
        last, games, attempts = history.get(name, (None, 0, 0))
        if last is not None and now - last < COOLDOWN:
            cooling += 1
            if earliest is None or last + COOLDOWN < earliest:
                earliest = last + COOLDOWN
            continue
        band = min(4, (strength - rating + 200) // 200)
        groups[band].append((name, strength, 1 / (1 + games + .25 * attempts)))
    if prefer_elite is not None:
        preferred = [[entry for entry in group if (entry[1] >= ELITE_RATING) == prefer_elite]
                     for group in groups]
        if any(preferred):
            groups = preferred
    # Preserve the 90% target when a stronger band is empty.
    upper = [i for i in range(1, 5) if groups[i]]
    if not upper and not groups[0]:
        logging.getLogger(__name__).info(
            'No eligible online BOTs (%s): total=%d busy/disabled=%d below %d or unrated=%d '
            'excluded=%d cooldown=%d next expiry=%s', speed, len(seen), unavailable,
            floor, low, excluded, cooling,
            time.strftime('%H:%M:%S', time.localtime(earliest)) if earliest is not None else '-')
        return None
    distribution = weights(results)
    if upper and (not groups[0] or rng.random() >= .10):
        band = rng.choices(upper, weights=[distribution[i] for i in upper])[0]
    else:
        band = 0
    pool = groups[band]
    return rng.choices(pool, weights=[row[2] for row in pool])[0][:2]


class History:
    def __init__(self, path=':memory:'):
        self.lock = threading.Lock()
        self.output = None if str(path) == ':memory:' else Path(path).with_suffix('.json')
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS opponent_ratings (id TEXT PRIMARY KEY, rating INTEGER);
            CREATE TABLE IF NOT EXISTS observations (
                id TEXT PRIMARY KEY, opponent TEXT, speed TEXT, stats TEXT);
            CREATE INDEX IF NOT EXISTS observed_opponent ON observations(opponent, speed);
            CREATE TABLE IF NOT EXISTS bots (name TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS challenges (
                seq INTEGER PRIMARY KEY, opponent TEXT, speed TEXT, rating INTEGER,
                sent REAL, id TEXT UNIQUE, status TEXT);
            CREATE INDEX IF NOT EXISTS by_opponent ON challenges(opponent, sent);
            CREATE TABLE IF NOT EXISTS games (
                id TEXT PRIMARY KEY, opponent TEXT, speed TEXT, finished REAL, score REAL);
        """)
        self._export()

    @contextmanager
    def _write(self):
        with self.lock:
            before = self.db.total_changes
            with self.db:
                yield
            if self.db.total_changes != before:
                self._export()

    def _profile(self, name, speed):
        rows = self.db.execute("""SELECT stats FROM observations WHERE opponent=? AND speed=?
                                  ORDER BY rowid DESC LIMIT 30""", (name.lower(), speed))
        return summarize([json.loads(r[0]) for r in rows])

    def profile(self, name, speed):
        with self.lock:
            return self._profile(name, speed)

    def _export(self):
        if self.output is None:
            return
        names = self.db.execute("""SELECT name FROM bots UNION SELECT opponent FROM challenges
                                  UNION SELECT opponent FROM games ORDER BY 1""")
        bots = {name: dict(history=[], accepted=0, declined=0, expired=0, excluded=False)
                for name, in names}
        for name, score in self.db.execute('SELECT opponent,score FROM games ORDER BY finished,rowid'):
            bots[name]['history'].append({1:'win', 0:'loss', .5:'draw'}[score])
        for name, status, count in self.db.execute("""SELECT opponent,status,count(*) FROM challenges
                WHERE status IN ('accepted','declined','expired') GROUP BY opponent,status"""):
            bots[name][status] = count
        for name, speed in self.db.execute('SELECT DISTINCT opponent,speed FROM observations'):
            bots[name].setdefault('profiles', {})[speed] = self._profile(name, speed)
        for name, in self.db.execute(BLOCKED, (MAX_UNANSWERED,)):
            bots[name]['excluded'] = True
        try:
            with tempfile.NamedTemporaryFile(mode='w', dir=self.output.parent, delete=False) as out:
                temp = Path(out.name)
                json.dump(bots, out, indent=2)
                out.write('\n')
            temp.replace(self.output)
        except OSError:
            logging.exception('Cannot refresh %s. SQLite history retained.', self.output)

    def import_pgn(self, paths, account):
        """Backfill results only. PGNs do not identify the challenger."""
        import chess.pgn
        rows = []
        for path in paths:
            with path.open(encoding='utf8') as stream:
                while h := chess.pgn.read_headers(stream):
                    white = h['White'].lower() == account.lower()
                    other = 'Black' if white else 'White'
                    if not white and h['Black'].lower() != account.lower():
                        continue
                    if h.get(other+'Title') != 'BOT' or not h.get('GameId'):
                        continue
                    score = {'1-0':1, '0-1':0, '1/2-1/2':.5}.get(h['Result'])
                    if score is None:
                        continue
                    stamp = datetime.strptime(h['UTCDate']+' '+h['UTCTime'], '%Y.%m.%d %H:%M:%S')
                    speed = next((v for v in ('bullet','blitz','rapid','classical')
                                  if v in h['Event'].lower()), 'other')
                    if not h['Event'].lower().startswith('rated '):
                        speed = 'casual'
                    rows.append((h['GameId'], h[other].lower(), speed,
                                 stamp.replace(tzinfo=timezone.utc).timestamp(), score if white else 1-score))
        with self._write():
            self.db.executemany('INSERT OR IGNORE INTO games VALUES(?,?,?,?,?)', rows)

    def choose(self, users, account, rating, speed):
        users = list(users)
        names = {(u.get('id') or u.get('username') or '').lower() for u in users}
        names.difference_update(('', account.lower()))
        now = time.time()
        with self._write():
            self.db.executemany('INSERT OR IGNORE INTO bots VALUES(?)', ((n,) for n in names))
            blocked = {name for name, in self.db.execute(BLOCKED, (MAX_UNANSWERED,))}
            history = {name: (last, games, attempts) for name, last, games, attempts in self.db.execute("""
                SELECT opponent, max(stamp), sum(game), sum(attempt) FROM (
                    SELECT opponent, sent AS stamp, 0 AS game, 1 AS attempt FROM challenges
                    UNION ALL SELECT opponent, finished, 1, 0 FROM games
                ) GROUP BY opponent""")}
            results = [r[0] for r in self.db.execute(
                'SELECT score FROM games WHERE speed=? ORDER BY finished DESC, rowid DESC LIMIT 10', (speed,))]
            # Target one in four completed games, bounded to the last 20 per speed.
            recent = [row[0] for row in self.db.execute("""
                SELECT r.rating FROM games g JOIN opponent_ratings r ON g.id=r.id
                WHERE g.speed=? ORDER BY g.finished DESC, g.rowid DESC LIMIT 19""", (speed,))]
            prefer_elite = sum(r >= ELITE_RATING for r in recent) < (len(recent) + 1) // 4
        return select(users, account, rating, speed, history, results, now,
                      prefer_elite=prefer_elite, blocked=blocked)

    def reserve(self, name, speed, rating):
        with self._write():
            self.db.execute('BEGIN IMMEDIATE')
            now = time.time()
            if self.db.execute('SELECT 1 FROM (' + BLOCKED + ') WHERE opponent=?',
                               (MAX_UNANSWERED, name)).fetchone():
                return None
            if self.db.execute('SELECT 1 FROM challenges WHERE opponent=? AND sent>?',
                               (name, now-COOLDOWN)).fetchone():
                return None
            return self.db.execute("INSERT INTO challenges(opponent,speed,rating,sent,status) VALUES(?,?,?,?,'unconfirmed')",
                                   (name, speed, rating, now)).lastrowid

    def sent(self, seq, identifier):
        with self._write():
            self.db.execute("""UPDATE challenges SET id=?, status=CASE
                WHEN EXISTS(SELECT 1 FROM games WHERE id=?) THEN 'accepted' ELSE 'pending' END
                WHERE seq=?""", (identifier, identifier, seq))

    def resolve(self, identifier, status):
        with self._write():
            self.db.execute("""UPDATE challenges SET status=? WHERE id=? AND
                (status='pending' OR ?='accepted' OR (status='canceled' AND ?='expired'))""",
                (status, identifier, status, status))

    def finished(self, identifier, opponent, speed, score, rating=None, *, observation=None, category=None):
        with self._write():
            self.db.execute('INSERT OR IGNORE INTO games VALUES(?,?,?,?,?)',
                            (identifier, opponent.lower(), speed, time.time(), score))
            if observation and observation.get('moves'):
                self.db.execute('INSERT OR IGNORE INTO observations VALUES(?,?,?,?)',
                                (identifier, opponent.lower(), category or speed, json.dumps(observation)))
            if type(rating) is int:
                self.db.execute('INSERT OR IGNORE INTO opponent_ratings VALUES(?,?)', (identifier, rating))
            else:
                self.db.execute("""INSERT OR IGNORE INTO opponent_ratings
                    SELECT id,rating FROM challenges WHERE id=? AND rating IS NOT NULL""", (identifier,))
            self.db.execute("UPDATE challenges SET status='accepted' WHERE id=?", (identifier,))
