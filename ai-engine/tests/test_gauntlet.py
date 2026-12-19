import json
import sys
import pytest
import chess
from evaluation.tournaments import gauntlet as g


def test_resume_balanced_schedule(monkeypatch, tmp_path):
    path = tmp_path / 'ratings.json'
    monkeypatch.setattr(sys, 'argv', ['gauntlet', '--output', str(path)])
    roster = {key: dict(g.BOT_ROSTER[key]) for key in ('miguel_v2', 'danibot_rookie', 'norisor')}
    monkeypatch.setattr(g, 'BOT_ROSTER', roster)
    monkeypatch.setattr(g, 'list_available_bots', lambda: [dict(id=k, **v) for k,v in roster.items()])
    monkeypatch.setattr(g.torch, 'set_num_threads', lambda n: None)
    calls = []
    def play(hero, opp, white, limit, opening):
        if len(calls) == 3:
            calls.append(None)
            raise KeyboardInterrupt
        calls.append(opp)
        return dict(score=1., reason='CHECKMATE', white=white, opening=opening)
    monkeypatch.setattr(g, 'play_single_game', play)
    with pytest.raises(KeyboardInterrupt):
        g.main()
    assert len(json.loads(path.read_text())['games']) == 3
    g.main()
    g.main()
    report = json.loads(path.read_text())
    assert len(calls) == 21 and report['complete']
    assert report['glicko2']['rating'] > 1500
    assert report['glicko2']['rd'] < 350
    for opp in ('danibot_rookie', 'norisor'):
        assert {(r['opening'], r['white']) for r in report['games'] if r['opponent'] == opp} == {
            (opening, color) for opening in g.OPENINGS for color in chess.COLORS}


def test_illegal_move_not_scored(monkeypatch):
    monkeypatch.setattr(g, 'get_bot_move', lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError):
        g.play_single_game('a', 'b', True, 220, g.OPENINGS[0])
