import csv
import threading
from types import SimpleNamespace
import chess
import pytest
from flask import Flask
import study_routes as study

@pytest.fixture
def client(tmp_path,monkeypatch):
    path=tmp_path/'puzzles.csv'
    with path.open('w') as stream:
        writer=csv.writer(stream);writer.writerow(['PuzzleId','FEN','Moves','Rating','Themes','GameUrl'])
        writer.writerow(['fixture',chess.STARTING_FEN,'e2e4 e7e5 g1f3 b8c6',1200,'opening','https://lichess.org/example'])
    app=Flask(__name__);app.config.update(TESTING=True,PUZZLE_CSV=path)
    board=chess.Board();board.push_uci('d2d4')
    sessions={'live-human':dict(game_type='pvp',player_colors={'one':True,'two':False},move_lock=threading.RLock(),game=SimpleNamespace(board=board))}
    study.register_study_routes(app,lambda:sessions,threading.RLock())
    return app.test_client()


def test_puzzle_setup_wrong_move_and_complete_line(client):
    result=client.get('/api/game/puzzles/next?minRating=1000&maxRating=1400')
    assert result.status_code==200
    puzzle=result.json
    assert puzzle['color']=='black' and puzzle['last_move']=='e2e4'
    assert 'line' not in puzzle and 'Moves' not in puzzle
    wrong=client.post('/api/game/puzzles/move',json={'token':puzzle['token'],'move':'d7d5'}).json
    assert not wrong['correct'] and wrong['board']==puzzle['board']
    hint=client.post('/api/game/puzzles/hint',json={'token':puzzle['token']}).json
    assert hint['square']=='e7'
    good=client.post('/api/game/puzzles/move',json={'token':puzzle['token'],'move':'e7e5'}).json
    assert good['correct'] and not good['solved'] and good['last_move']=='g1f3'
    final=client.post('/api/game/puzzles/move',json={'token':puzzle['token'],'move':'b8c6'}).json
    assert final['solved']
    duplicate=client.post('/api/game/puzzles/move',json={'token':puzzle['token'],'move':'b8c6'}).json
    assert duplicate['board']==final['board']


def test_puzzle_validation_and_expiry(client):
    assert client.get('/api/game/puzzles/next?minRating=3000&maxRating=1000').status_code==400
    assert client.post('/api/game/puzzles/move',json={'token':'missing','move':'e2e4'}).status_code==404


def test_spectator_lists_human_matches_without_exposing_player_ids(client):
    matches=client.get('/api/game/live').json['matches']
    assert matches[0]['id']=='live-human'
    assert 'player_colors' not in matches[0]
    board=client.get('/api/game/live/live-human').json
    assert board['moves'][0]['uci']=='d2d4'
    assert client.post('/api/game/live/live-human',json={'move':'e7e5'}).status_code==405


def test_stockfish_level_is_explicit_when_elo_unavailable():
    class Engine:
        options={'UCI_Elo':SimpleNamespace(min=1320,max=3190),'UCI_LimitStrength':True,'Skill Level':True}
        def configure(self,opts):self.config=opts
    engine=Engine()
    assert '~1200' in study.configure_strength(engine,1200)
    assert 'Skill Level' in engine.config
    assert 'UCI Elo' in study.configure_strength(engine,1600)
    assert engine.config['UCI_Elo']==1600
