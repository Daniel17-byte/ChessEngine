import base64
import hmac
import time
import pytest
from flask import Flask
from api import progress
from core.glicko import update


def test_glickman_example():
    r, rd, vol = update((1500,200,.06), [(1400,30,1),(1550,100,0),(1700,300,0)])
    assert r == pytest.approx(1464.06, abs=.01)
    assert rd == pytest.approx(151.52, abs=.01)
    assert vol == pytest.approx(.059996,abs=.000001)


@pytest.fixture()
def api(tmp_path,monkeypatch):
    monkeypatch.setenv('CHESS_PROGRESS_DB',str(tmp_path/'progress.db'))
    app=Flask(__name__)
    progress.register_progress(app)
    key=b'x'*32
    app.config.update(TESTING=True,PROGRESS_SECRET=key)
    client=app.test_client()
    def call(uid='',pool='bullet',**data):
        headers={}
        if uid:
            name=base64.urlsafe_b64encode(uid.upper().encode()).decode()
            value=f'{uid}.{name}.{int(time.time()*1000)}'
            headers['X-Progress-Identity']=value+'.'+hmac.digest(key,value.encode(),'sha256').hex()
        url='/api/game/progress/state?pool='+('bullet' if pool=='friend' else pool)
        if data:
            return client.post(url,headers=headers,json={**data,'pool':pool})
        return client.get(url,headers=headers)
    with app.app_context():
        call('a')
        call('b')
        yield call


def start(api):
    assert api('a',action='invite',target='b').status_code==200
    return api('b',action='accept',target='a').json['game']


def test_rated_game(api):
    assert api(action='invite',target='a').status_code==401
    game=start(api)
    white,black=game['white'],game['black']
    def move(uid,ply,uci):
        return api(uid,action='move',id=game['id'],ply=ply,move=uci)
    assert move(black,0,'e7e5').status_code==409
    assert move(white,0,'0000').status_code==400
    assert move(white,0,'f2f3').status_code==200
    assert move(white,0,'f2f3').status_code==409
    move(black,1,'e7e5')
    move(white,2,'g2g4')
    assert move(black,3,'d8h4').json['game']['result']=='0-1'
    assert move(black,3,'d8h4').status_code==409
    assert api(white).json['profile']['rating'] < 1500
    assert api(black).json['profile']['colors']['black']==[1,0,0]
    assert api(black,'rapid').json['profile']['games']==0
    assert api().json['leaders'][0]['id']==black
    assert 'game' not in api().json


def test_flag_and_friends(api,monkeypatch):
    api('a','friend',action='invite',target='b')
    assert api('b','friend',action='accept',target='a').json['friends']==['a']
    game=start(api)
    monkeypatch.setattr(time,'time',lambda:game['since']+61)
    assert api(game['white'],action='move',id=game['id'],ply=0,move='e2e4').status_code==409
    assert api('a').json['game']['w']==0
    assert api('a').json['game']['result']=='0-1'
    assert api('a').json['profile']['games']==1


def test_first_attempt_only(api):
    state={'actor':('a','A'),'color':'white','row':{'Rating':1700,'PuzzleId':'one'}}
    progress.puzzle_result(state,0)
    progress.puzzle_result(dict(state,rated=False),1)
    profile=api('a','puzzles').json['profile']
    assert profile['games']==1 and profile['rating']<1500
