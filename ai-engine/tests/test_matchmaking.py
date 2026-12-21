from collections import Counter
import random

from integrations.lichess.matchmaking import History, COOLDOWN, select, weights


def bot(name, rating):
    return {'id': name, 'perfs': {'blitz': {'rating': rating}}}


def test_distribution_and_results():
    users = [bot(str(n), 2001+n*200) for n in range(5)]
    rng = random.Random(18)
    counts = Counter(select(users, 'me', 2200, 'blitz', {}, [], 0, rng)[0] for _ in range(10000))
    print(counts)
    for n, percentage in enumerate(weights([])):
        assert abs(counts[str(n)] / 100 - percentage) < 1.5
    assert weights([1]*5)[4] > weights([])[4] > weights([0]*5)[4]


def test_restart_cooldown_and_results(tmp_path, monkeypatch):
    stamp = 100000
    monkeypatch.setattr('integrations.lichess.matchmaking.time.time', lambda: stamp)
    path = tmp_path/'test.sqlite3'
    history = History(path)
    seq = history.reserve('rival', 'bullet', 1900)
    history.sent(seq, 'abc')
    history.resolve('abc', 'declined')
    history.db.close()
    history = History(path)
    assert history.db.execute('SELECT status FROM challenges').fetchone()[0] == 'declined'
    users = [bot('RIVAL', 2001)]
    assert history.reserve('rival', 'blitz', 2001) is None
    assert history.choose(users, 'me', 1800, 'blitz') is None
    stamp += COOLDOWN
    assert history.choose(users, 'me', 1800, 'blitz') == ('rival', 2001)
    history.sent(history.reserve('rival', 'blitz', 2001), 'game')
    for _ in range(2):
        history.finished('game', 'rival', 'blitz', .5)
    assert history.db.execute('SELECT count(*) FROM games').fetchone()[0] == 1
    assert history.db.execute("SELECT status FROM challenges WHERE id='game'").fetchone()[0] == 'accepted'
    history.db.close()


def test_rating_filter_and_diversity():
    users = [bot('me', 1800), bot('low', 1599), bot('unknown', None),
             dict(bot('busy', 1810), playing=True), bot('top', 2650)]
    assert select(users, 'me', 1800, 'blitz', {}, [], 0) == ('top', 2650)
    rng = random.Random(5)
    users = [bot('often', 2100), bot('rare', 2100)]
    assert sum(select(users, 'me', 1800, 'blitz', {'often': (0, 9, 0)}, [], 50000, rng)[0]
               == 'rare' for _ in range(500)) > 400


def test_json_and_skipping_unresponsive_after_restart(tmp_path, monkeypatch):
    import json
    stamp = 100000
    monkeypatch.setattr('integrations.lichess.matchmaking.time.time', lambda: stamp)
    path = tmp_path/'account.sqlite3'
    history = History(path)
    for i, status in enumerate(['canceled', 'declined', 'expired', 'declined']):
        seq = history.reserve('silent', 'bullet', 1900)
        assert seq is not None
        history.sent(seq, str(i))
        history.resolve(str(i), status)
        stamp += COOLDOWN
    history.db.close()
    history = History(path)
    users = [bot('SILENT', 2100), bot('next', 2100)]
    assert history.choose(users, 'me', 1800, 'blitz') == ('next', 2100)
    assert history.reserve('silent', 'bullet', 1900) is None
    data = json.loads(path.with_suffix('.json').read_text())
    assert data['silent'] == dict(history=[], accepted=0, declined=2, expired=1, excluded=True)
    assert data['next']['accepted'] == 0
    history.resolve('3', 'accepted')
    for game, score in [('3', 1), ('incoming', 0), ('another', .5), ('another', .5)]:
        history.finished(game, 'Silent', 'blitz', score)
    data = json.loads(path.with_suffix('.json').read_text())
    assert data['silent']['history'] == ['win', 'loss', 'draw']
    assert data['silent']['accepted'] == 1 and not data['silent']['excluded']
    history.db.close()


def test_completed_game_mix(tmp_path):
    h = History(tmp_path/'mix.sqlite3')
    choose = lambda users: h.choose(users, 'me', 1800, 'blitz')
    assert choose([bot('low', 1999)]) is None
    assert choose([bot('boundary', 2000)]) is None
    ratings = []
    for i in range(40):
        pool = [bot('regular'+str(i), 2001), bot('elite'+str(i), 2500)]
        name, rating = choose(pool)
        if i == 3:
            assert choose(pool[:1])[1] == 2001
            assert choose(pool) == (name, 2500)
        h.finished(str(i), name, 'blitz', 0., rating)
        ratings.append(rating)
    assert ratings == [2001, 2001, 2001, 2500] * 10
    h.db.close()


def test_empty_pool_explains_filters(caplog):
    users = [bot('low', 2000), bot('silent', 2200), bot('recent', 2400),
             dict(bot('busy', 2600), playing=True)]
    with caplog.at_level('INFO'):
        assert select(users, 'me', 1800, 'blitz', {'recent': (99, 1, 0)}, [], 100,
                      blocked={'silent'}) is None
    assert 'total=4 busy/disabled=1 below 2001 or unrated=1 excluded=1 cooldown=1' in caplog.text
