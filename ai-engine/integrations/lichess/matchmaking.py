"""Rating-relative selection and durable, account-specific Lichess history."""
import random
import sqlite3
import threading
import time

COOLDOWN = 12 * 3600


def weights(results):
    if len(results) >= 5:
        score = sum(results) / len(results)
        if score >= .65:
            return (10, 15, 30, 35, 10)
        if score <= .35:
            return (10, 50, 25, 12, 3)
    return (10, 30, 35, 20, 5)


def select(users, account, rating, speed, history, results, now, rng=random):
    groups = [[] for _ in range(5)]
    seen = set()
    for user in users:
        name = (user.get('id') or user.get('username') or '').lower()
        if not name or name == account or name in seen or user.get('disabled') or user.get('playing'):
            continue
        strength = user.get('perfs', {}).get(speed, {}).get('rating')
        if type(strength) is not int or strength < rating - 200:
            continue
        last, games, attempts = history.get(name, (None, 0, 0))
        if last is not None and now - last < COOLDOWN:
            continue
        seen.add(name)
        band = min(4, (strength - rating + 200) // 200)
        groups[band].append((name, strength, 1 / (1 + games + .25 * attempts)))
    # Preserve the 90% target when a stronger band is empty.
    upper = [i for i in range(1, 5) if groups[i]]
    if not upper and not groups[0]:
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
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS challenges (
                seq INTEGER PRIMARY KEY, opponent TEXT, speed TEXT, rating INTEGER,
                sent REAL, id TEXT UNIQUE, status TEXT);
            CREATE INDEX IF NOT EXISTS by_opponent ON challenges(opponent, sent);
            CREATE TABLE IF NOT EXISTS games (
                id TEXT PRIMARY KEY, opponent TEXT, speed TEXT, finished REAL, score REAL);
        """)

    def choose(self, users, account, rating, speed):
        now = time.time()
        with self.lock:
            history = {name: (last, games, attempts) for name, last, games, attempts in self.db.execute("""
                SELECT opponent, max(stamp), sum(game), sum(attempt) FROM (
                    SELECT opponent, sent AS stamp, 0 AS game, 1 AS attempt FROM challenges
                    UNION ALL SELECT opponent, finished, 1, 0 FROM games
                ) GROUP BY opponent""")}
            results = [r[0] for r in self.db.execute(
                'SELECT score FROM games WHERE speed=? ORDER BY finished DESC, rowid DESC LIMIT 10', (speed,))]
        return select(users, account, rating, speed, history, results, now)

    def reserve(self, name, speed, rating):
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            now = time.time()
            if self.db.execute('SELECT 1 FROM challenges WHERE opponent=? AND sent>?',
                               (name, now-COOLDOWN)).fetchone():
                return None
            return self.db.execute("INSERT INTO challenges(opponent,speed,rating,sent,status) VALUES(?,?,?,?,'unconfirmed')",
                                   (name, speed, rating, now)).lastrowid

    def sent(self, seq, identifier):
        with self.lock, self.db:
            self.db.execute("""UPDATE challenges SET id=?, status=CASE
                WHEN EXISTS(SELECT 1 FROM games WHERE id=?) THEN 'accepted' ELSE 'pending' END
                WHERE seq=?""", (identifier, identifier, seq))

    def resolve(self, identifier, status):
        with self.lock, self.db:
            self.db.execute("UPDATE challenges SET status=? WHERE id=? AND status='pending'", (status, identifier))

    def finished(self, identifier, opponent, speed, score):
        with self.lock, self.db:
            self.db.execute('INSERT OR IGNORE INTO games VALUES(?,?,?,?,?)',
                            (identifier, opponent.lower(), speed, time.time(), score))
            self.db.execute("UPDATE challenges SET status='accepted' WHERE id=?", (identifier,))
