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
