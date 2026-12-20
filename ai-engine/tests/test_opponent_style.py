import json
import chess
from integrations.lichess.style import observe, summarize, weights
from integrations.lichess.matchmaking import History
from search.opponent import reply_width


def test_profiles_are_per_speed_and_reconnect_safe(tmp_path):
    b = chess.Board()
    b.push_san("e4")
    reply = b.parse_san("d5")
    forecasts = {1: (b.fen(), [b.parse_san("e5"), reply], [reply], 1200)}
    b.push(reply)
    b.push_san("exd5")
    b.push_san("Qxd5")
    obs = observe(b, chess.WHITE, forecasts)
    path = tmp_path / "bots.sqlite3"
    h = History(path)
    for _ in range(2):
        h.finished("one", "Rival", "blitz", 1, observation=obs)
    h.db.close()
    h = History(path)
    profile = h.profile("RIVAL", "blitz")
    assert profile["games"] == 1 and profile["moves"] == 2
    assert profile["capture_rate"] == .5 and profile["policy_top1"] == 0
    assert profile["policy_top5"] == profile["ponder_hit_rate"] == 1
    assert profile["average_ms"] == 1200
    assert h.profile("rival", "bullet")["games"] == 0
    assert json.loads(path.with_suffix(".json").read_text())["rival"]["profiles"]["blitz"] == profile
    h.db.close()


def test_adaptation_preserves_time_limits():
    obs = observe(chess.Board(), chess.WHITE, {})
    obs.update(moves=25, checks=4, predictions=15, top5=7)
    profile = summarize([obs])
    assert profile['style'] == 'unpredictable'
    assert weights(7, profile)[0] < weights(7, {})[0]
    assert reply_width(profile, 0, False, 1) == 8
    assert reply_width(dict(profile, rating=2600), 4, True, 1) == 12
    assert reply_width(profile, 4, True, 1, 2000) == 3
    obs['top5'] = 12
    assert summarize([obs])['style'] == 'tactical'
    assert summarize([dict(obs, moves=5, predictions=3)])['style'] == 'unknown'


def test_completed_game_populates_next_profile(tmp_path):
    from unittest.mock import Mock
    from integrations.lichess.lichess_bot import Runner
    history = History(tmp_path/'match.sqlite3')
    api = Mock()
    runner = Runner(api, Mock(), 'me', history=history)
    event = dict(type='gameFull', white={'id':'me'},
                 black={'id':'rival', 'title':'BOT', 'rating':2550}, speed='blitz',
                 state=dict(status='mate', winner='black', moves='f2f3 e7e5 g2g4 d8h4'))
    api.stream.return_value = [event]
    runner.game('one')
    runner.game('two')
    assert runner.bot.mcts.opponent_profile['games'] == 1
    assert runner.bot.mcts.opponent_profile['rating'] == 2550
    assert history.profile('rival','blitz')['moves'] == 4
    assert not api.request.called
    history.db.close()
