import time
import pytest
from flask import Flask
from api.admin_auth import install_admin_auth


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv('CHESS_ADMIN_TOKEN', 'a' * 48)
    instance = Flask(__name__)
    install_admin_auth(instance)
    instance.add_url_rule('/api/admin/training/start', view_func=lambda: {'ok': True}, methods=['POST'])
    instance.add_url_rule('/api/admin/models', endpoint='models', view_func=lambda: {'ok': True})
    instance.add_url_rule('/api/game/board', endpoint='board', view_func=lambda: {'ok': True})
    return instance


def test_guard_covers_reads_writes_and_does_not_block_game(app):
    client = app.test_client()
    assert client.get('/api/admin/models').status_code == 401
    assert client.post('/api/admin/training/start').status_code == 401
    assert client.get('/api/game/board').status_code == 200
    assert client.post('/api/admin/session', json={'token': 'wrong'}).status_code == 401
    response = client.post('/api/admin/session', json={'token': 'a' * 48})
    assert response.status_code == 200
    cookie = response.headers['Set-Cookie']
    assert 'HttpOnly' in cookie and 'SameSite=Strict' in cookie
    assert client.get('/api/admin/models').status_code == 200
    assert client.post('/api/admin/training/start').status_code == 200
    assert client.post('/api/admin/training/start', headers={'Origin': 'https://other.invalid'}).status_code == 403
    client.delete('/api/admin/session')
    assert client.get('/api/admin/models').status_code == 401


def test_unconfigured_and_expired_fail_closed(app):
    client = app.test_client()
    client.post('/api/admin/session', json={'token': 'a' * 48})
    with client.session_transaction() as session:
        session['admin_issued'] = time.time() - 8 * 3600 - 1
    assert client.get('/api/admin/models').status_code == 401
    app.config['ADMIN_ACCESS_TOKEN'] = ''
    assert client.post('/api/admin/session', json={'token': ''}).status_code == 503
    assert client.get('/api/admin/models').status_code == 401


def test_socket_requires_admin_and_logout_disconnects(monkeypatch):
    import api.app as api
    monkeypatch.setitem(api.app.config, 'ADMIN_ACCESS_TOKEN', 's' * 48)
    client = api.app.test_client()
    anonymous = api.socketio.test_client(api.app, flask_test_client=client)
    assert not anonymous.is_connected()
    client.post('/api/admin/session', json={'token': 's' * 48})
    authenticated = api.socketio.test_client(api.app, flask_test_client=client)
    try:
        assert authenticated.is_connected()
        assert {event['name'] for event in authenticated.get_received()} >= {'training_status', 'elo_status'}
        client.delete('/api/admin/session')
        assert not authenticated.is_connected()
    finally:
        if authenticated.is_connected(): authenticated.disconnect()


def test_lan_same_origin_and_proxy_origin(app, monkeypatch):
    client = app.test_client()
    public = 'http://192.168.10.20:3000'
    response = client.post('/api/admin/session', base_url=public,
                           headers={'Origin': public}, json={'token': 'a' * 48})
    assert response.status_code == 200
    assert client.post('/api/admin/session', base_url=public,
                       headers={'Origin': 'http://attacker.invalid'}, json={'token': 'a' * 48}).status_code == 403
    headers = {'Origin': public, 'X-Forwarded-Host': '192.168.10.20:3000', 'X-Forwarded-Proto': 'http'}
    assert client.post('/api/admin/session', headers=headers, json={'token': 'a' * 48}).status_code == 403
    monkeypatch.setenv('CHESS_TRUST_PROXY', '1')
    assert client.post('/api/admin/session', headers=headers, json={'token': 'a' * 48}).status_code == 200


def test_socket_origin_policy_matches_http(monkeypatch):
    from api.admin_auth import allowed_origin
    monkeypatch.setenv('CHESS_TRUST_PROXY', '1')
    env = {'wsgi.url_scheme': 'http', 'HTTP_HOST': 'ai-engine:5050',
           'HTTP_X_FORWARDED_HOST': 'chess.local:3000', 'HTTP_X_FORWARDED_PROTO': 'http'}
    assert allowed_origin('http://chess.local:3000', env)
    assert not allowed_origin('http://other.local:3000', env)


def test_http_api_rejects_untrusted_origins_and_bad_json():
    import api.app as api
    client = api.app.test_client()
    path = '/api/game/start_new_game'
    denied = client.post(path, headers={'Origin':'https://other.invalid'}, json={})
    assert denied.status_code == 403
    assert 'Access-Control-Allow-Origin' not in denied.headers
    assert client.post(path, headers={'Sec-Fetch-Site':'cross-site'}, json={}).status_code == 403
    assert client.post(path, json=['invalid']).status_code == 400
    assert client.post(path, json={'matchId':{}}).status_code == 400
    assert client.post(path, json={'value':'a' * 1048576}).status_code == 413


def test_match_ticket_bound_to_player_color_and_match(monkeypatch):
    import hmac
    import api.app as api
    key = b'x' * 32
    monkeypatch.setitem(api.app.config, 'PROGRESS_SECRET', key)
    client = api.app.test_client()
    issued = int(time.time() * 1000)
    sig = hmac.digest(key, f'seat:817:p1:white:{issued}'.encode(), 'sha256').hex()
    data = dict(matchId=817, gameType='pvp', playerId='p1', playerColor='white')
    start = '/api/game/start_new_game'
    assert client.post(start, json=data).status_code == 403
    data['ticket'] = f'{issued}.{sig}'
    for change in (dict(playerId='p2'), dict(playerColor='black'), dict(matchId=818)):
        assert client.post(start, json=dict(data, **change)).status_code == 403
    try:
        token = client.post(start, json=data).json['chatToken']
        move = dict(matchId=817, playerId='p1', move='e2e4')
        assert client.post('/api/game/make_move', json=move).status_code == 403
        assert client.post('/api/game/make_move', json=dict(move, token='bad')).status_code == 403
        assert client.post('/api/game/make_move', json=dict(move, token=token)).status_code == 200
        assert client.post('/api/game/reset', json=move).status_code == 403
        assert client.post(start, json=dict(move, gameType='ai')).status_code == 409
        monkeypatch.setattr(time, 'time', lambda: issued/1000 + 31)
        assert not api.valid_ticket('817','p1','white',data['ticket'])
    finally:
        api.game_sessions.pop('817', None)


@pytest.mark.parametrize('flag', ['1', 'true'])
def test_secure_admin_cookie(monkeypatch, flag):
    monkeypatch.setenv('CHESS_ADMIN_TOKEN', 'a' * 48)
    monkeypatch.setenv('CHESS_SECURE_COOKIES', flag)
    instance = Flask(__name__)
    install_admin_auth(instance)
    response = instance.test_client().post('/api/admin/session', json={'token':'a' * 48})
    assert 'Secure' in response.headers['Set-Cookie']
