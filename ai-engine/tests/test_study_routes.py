import csv
import threading
from types import SimpleNamespace
import chess
import pytest
from flask import Flask
import api.study_routes as study

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(study, 'installed_elo_options', lambda: {'min':1320,'max':3190,'ratings':[1320,1600,2000,2200,3190],'default':2000})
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
    with pytest.raises(ValueError):
        study.configure_strength(engine,1200)
    assert 'UCI Elo' in study.configure_strength(engine,1600)
    assert engine.config['UCI_Elo']==1600


def test_live_models_have_independent_strategies(client, monkeypatch):
    import core.chess_ai as ai
    calls=[]
    jobs=[]
    class Bot:
        def __init__(self, **config): self.config=config;calls.append(('load',config))
        def select_move(self, board, strategy):
            calls.append(('move',self.config['model_id'],strategy,board.turn))
            if len(board.move_stack)>=2: raise RuntimeError('test finished')
            return next(iter(board.legal_moves))
    class Thread:
        def __init__(self,target,args,**kwargs):jobs.append(lambda:target(*args))
        def start(self):pass
    monkeypatch.setattr(ai,'ChessAI',Bot)
    monkeypatch.setattr(study.threading,'Thread',Thread)
    monkeypatch.setattr(study.time,'sleep',lambda _:None)
    monkeypatch.setattr(study,'model_path',lambda name:name)
    monkeypatch.setattr(study,'stockfish_path',lambda:None)
    response=client.post('/api/game/live/create',json={
        'white':{'modelId':'miguelV2_best.pth','strategy':'mcts'},
        'black':{'modelId':'norisor.pth','strategy':'model'}})
    assert response.status_code==200
    jobs[0]()
    assert calls[2]==('move','miguelV2_best.pth','mcts',True)
    assert calls[3]==('move','norisor.pth','model',False)
    state=client.get('/api/game/live/'+response.json['id']).json
    assert len(state['moves'])==2
    assert state['white']=='Miguel V2 · MCTS'
    assert state['black']=='Norisor V1 · MODEL'
    assert state['participants']['white']['strategy']=='mcts'


@pytest.mark.parametrize('side',[
    {'modelId':'../secret'}, {'modelId':'danibot.pth','strategy':'invalid'},
    {'modelId':'stockfish','rating':True}, {'modelId':'stockfish','rating':9999}, []
])
def test_live_rejects_invalid_participants(client,side):
    assert client.post('/api/game/live/create',json={'white':side}).status_code==400


def test_live_stop_requires_creator_and_limits_active_games(client,monkeypatch):
    monkeypatch.setattr(study.threading.Thread,'start',lambda self:None)
    monkeypatch.setattr(study,'model_path',lambda name:name)
    config={'white':{'modelId':'danibot.pth'},'black':{'modelId':'danibot.pth','strategy':'mcts'}}
    first=client.post('/api/game/live/create',json=config).json
    assert client.post('/api/game/live/create',json=config).status_code==200
    assert client.post('/api/game/live/create',json=config).status_code==409
    url='/api/game/live/'+first['id']+'/stop'
    assert client.post(url,json={'stopToken':'wrong'}).status_code==403
    assert client.post(url,json={'stopToken':first['stopToken']}).status_code==200


def test_two_stockfish_instances_keep_separate_levels_and_close(client,monkeypatch):
    jobs=[]; engines=[]
    class Engine:
        options={'UCI_Elo':SimpleNamespace(min=1320,max=3190),'UCI_LimitStrength':True}
        def __init__(self):self.closed=False;engines.append(self)
        def configure(self,config):self.config=config
        def play(self,board,limit):
            if len(board.move_stack)>=2:raise RuntimeError('test finished')
            return SimpleNamespace(move=next(iter(board.legal_moves)))
        def quit(self):self.closed=True
    class Thread:
        def __init__(self,target,args,**kwargs):jobs.append(lambda:target(*args))
        def start(self):pass
    monkeypatch.setattr(study.threading,'Thread',Thread)
    monkeypatch.setattr(study.time,'sleep',lambda _:None)
    monkeypatch.setattr(study,'stockfish_path',lambda:'/test/stockfish')
    monkeypatch.setattr(study.chess.engine.SimpleEngine,'popen_uci',lambda *a,**k:Engine())
    result=client.post('/api/game/live/create',json={'white':{'modelId':'stockfish','rating':1600},'black':{'modelId':'stockfish','rating':2200}})
    assert result.status_code==200
    jobs[0]()
    assert [e.config['UCI_Elo'] for e in engines]==[1600,2200]
    assert all(e.closed for e in engines)
    state=client.get('/api/game/live/'+result.json['id']).json
    assert len(state['moves'])==2
    assert state['white']=='Stockfish 1600 (UCI Elo)'


def test_daily_puzzle_has_independent_attempts(client):
    a, b = [client.get('/api/game/puzzles/next?daily=1').json for _ in range(2)]
    assert a['puzzleId'] == b['puzzleId']
    assert a['token'] != b['token']


def test_rated_puzzle_checks_owner_and_hint(client, monkeypatch):
    monkeypatch.setattr(study, 'identity', lambda: ('one','Player'))
    results = []
    monkeypatch.setattr(study, 'puzzle_result', lambda state,score: results.append(score))
    token = client.get('/api/game/puzzles/next?daily=1').json['token']
    monkeypatch.setattr(study, 'identity', lambda: ('two','Other'))
    assert client.post('/api/game/puzzles/hint',json={'token':token}).status_code==403
    assert client.post('/api/game/puzzles/move',json={'token':token,'move':'d7d5'}).status_code==403
    assert not results
    monkeypatch.setattr(study, 'identity', lambda: ('one','Player'))
    assert client.post('/api/game/puzzles/hint',json={'token':token}).status_code==200
    assert results == [0]
