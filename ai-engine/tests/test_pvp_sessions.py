import time

import pytest

import api.app as app_module


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(app_module, "valid_ticket", lambda *args: True)
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def reset_match_sessions():
    # Keep only the default AI session between tests.
    with app_module.session_lock:
        keep_default = app_module.game_sessions.get(app_module.DEFAULT_SESSION_ID)
        app_module.game_sessions.clear()
        app_module.game_sessions[app_module.DEFAULT_SESSION_ID] = keep_default or app_module.create_session()



def test_pvp_sessions_are_isolated_between_matches(client):
    start_m1_white = client.post(
        "/api/game/start_new_game",
        json={"gameType": "pvp", "playerColor": "white", "matchId": "m1", "playerId": "p1"},
    )
    start_m1_black = client.post(
        "/api/game/start_new_game",
        json={"gameType": "pvp", "playerColor": "black", "matchId": "m1", "playerId": "p2"},
    )
    start_m2_white = client.post(
        "/api/game/start_new_game",
        json={"gameType": "pvp", "playerColor": "white", "matchId": "m2", "playerId": "p3"},
    )
    start_m2_black = client.post(
        "/api/game/start_new_game",
        json={"gameType": "pvp", "playerColor": "black", "matchId": "m2", "playerId": "p4"},
    )

    assert start_m1_white.status_code == 200
    assert start_m1_black.status_code == 200
    assert start_m2_white.status_code == 200
    assert start_m2_black.status_code == 200

    move_m1 = client.post(
        "/api/game/make_move",
        json={"matchId": "m1", "playerId": "p1", "token": start_m1_white.json["chatToken"], "move": "e2e4"},
    )
    move_m2 = client.post(
        "/api/game/make_move",
        json={"matchId": "m2", "playerId": "p3", "token": start_m2_white.json["chatToken"], "move": "d2d4"},
    )

    assert move_m1.status_code == 200
    assert move_m2.status_code == 200

    board_m1 = client.get("/api/game/get_board?matchId=m1").get_json()
    board_m2 = client.get("/api/game/get_board?matchId=m2").get_json()

    assert board_m1["board"] != board_m2["board"]
    assert board_m1["turn"] == "black"
    assert board_m2["turn"] == "black"



def test_pvp_move_requires_registered_player(client):
    client.post(
        "/api/game/start_new_game",
        json={"gameType": "pvp", "playerColor": "white", "matchId": "m3", "playerId": "owner"},
    )

    unauthorized = client.post(
        "/api/game/make_move",
        json={"matchId": "m3", "playerId": "intruder", "move": "e2e4"},
    )

    assert unauthorized.status_code == 403
    assert "not registered" in unauthorized.get_json()["error"]



def test_cleanup_removes_stale_sessions():
    with app_module.session_lock:
        app_module.game_sessions["fresh"] = app_module.create_session(game_type="pvp", player_color=app_module.chess.WHITE)
        app_module.game_sessions["stale"] = app_module.create_session(game_type="pvp", player_color=app_module.chess.WHITE)
        app_module.game_sessions["stale"]["last_accessed"] = (
            time.time() - app_module.SESSION_TTL_SECONDS - 10
        )

    removed = app_module.cleanup_expired_sessions(now=time.time())

    assert "stale" in removed
    assert "fresh" not in removed
    assert "stale" not in app_module.game_sessions
    assert "fresh" in app_module.game_sessions



@pytest.mark.parametrize("move", [123, [], {}, "xxxx", "e9e4", "e2e4qq"])
def test_malformed_moves_are_client_errors(client, move):
    client.post("/api/game/start_new_game", json={"gameType": "pvp", "matchId": "invalid", "playerId": "w"})
    before = client.get("/api/game/get_board?matchId=invalid").get_json()["board"]
    response = client.post("/api/game/make_move", json={"matchId": "invalid", "playerId": "w", "move": move})
    assert response.status_code == 400
    assert client.get("/api/game/get_board?matchId=invalid").get_json()["board"] == before


def test_pvp_seats_cannot_be_taken_or_swapped(client):
    base = {"gameType": "pvp", "matchId": "seats", "playerColor": "white", "playerId": "owner"}
    assert client.post("/api/game/start_new_game", json=base).status_code == 200
    assert client.post("/api/game/start_new_game", json=base).status_code == 200
    assert client.post("/api/game/start_new_game", json={**base, "playerId": "intruder"}).status_code == 409
    assert client.post("/api/game/start_new_game", json={**base, "playerColor": "black"}).status_code == 409
    assert client.post("/api/game/set_player_color", json={"matchId": "seats", "playerId": "intruder", "color": "white"}).status_code == 409
    assert client.post("/api/game/start_new_game", json={**base, "playerId": "opponent", "playerColor": "black"}).status_code == 200


def test_fools_mate_and_reconnect_preserve_completed_board(client):
    tokens = {}
    for player, color in [("w", "white"), ("b", "black")]:
        tokens[player] = client.post("/api/game/start_new_game", json={"gameType": "pvp", "matchId": "mate", "playerId": player, "playerColor": color}).json["chatToken"]
    for player, move in [("w", "f2f3"), ("b", "e7e5"), ("w", "g2g4"), ("b", "d8h4")]:
        response = client.post("/api/game/make_move", json={"matchId": "mate", "playerId": player, "token": tokens[player], "move": move})
        assert response.status_code == 200
    final = response.get_json()
    assert final["is_checkmate"]
    reconnect = client.post("/api/game/start_new_game", json={"gameType": "pvp", "matchId": "mate", "playerId": "w", "playerColor": "white"})
    assert reconnect.get_json()["board"] == final["board"]
    assert client.post("/api/game/make_move", json={"matchId": "mate", "playerId": "w", "token": tokens["w"], "move": "a2a3"}).status_code == 400


def test_cpu_inference_override(monkeypatch):
    monkeypatch.setenv("CHESS_INFERENCE_DEVICE", "cpu")
    ai = app_module.ChessAI(default_strategy="model", load_model_from_disk=False)
    assert ai.device.type == "cpu"
    board = app_module.chess.Board()
    assert ai.select_move(board) in board.legal_moves

@pytest.mark.parametrize('color,moves,remaining', [
    ('white', ['e2e4', 'e7e5'], []),
    ('black', ['e2e4', 'e7e5', 'g1f3'], ['e2e4']),
])
def test_undo_restores_human_turn_and_history(client, color, moves, remaining):
    session = app_module.create_session(game_type='pvp')
    session['game_type'] = 'ai'
    session['default_player_color'] = color == 'white'
    app_module.game_sessions['undo-test'] = session
    for move in moves:
        session['game'].board.push_uci(move)
    response = client.post('/api/game/undo', json={'matchId': 'undo-test'})
    assert response.status_code == 200
    data = response.get_json()
    assert data['turn'] == color
    assert [move['uci'] for move in data['moves']] == remaining
    assert data['last_move'] == (remaining[-1] if remaining else None)
    assert client.post('/api/game/undo', json={'matchId': 'undo-test'}).status_code == 409


def test_undo_rejects_pvp_without_changing_board(client):
    session = app_module.create_session(game_type='pvp')
    app_module.game_sessions['no-undo'] = session
    session['game'].board.push_uci('e2e4')
    fen = session['game'].board.fen()
    assert client.post('/api/game/undo', json={'matchId': 'no-undo'}).status_code == 403
    assert session['game'].board.fen() == fen


def test_history_contains_san_and_castling(client):
    session = app_module.create_session(game_type='pvp')
    app_module.game_sessions['history'] = session
    for move in ['e2e4', 'e7e5', 'g1f3', 'b8c6', 'f1c4', 'g8f6', 'e1g1']:
        session['game'].board.push_uci(move)
    data = client.get('/api/game/get_board?matchId=history').get_json()
    assert data['last_move'] == 'e1g1'
    assert {k: data['moves'][-1][k] for k in ('uci', 'san', 'color')} == {'uci': 'e1g1', 'san': 'O-O', 'color': 'white'}
    assert data['moves'][-1]['fen'] == data['board']
    assert data['moves'][-1]['before_fen'] == data['moves'][-2]['fen']
    assert 'category' in data['moves'][-1]['quality']


def test_deferred_move_returns_before_ai_and_reply_is_idempotent(client, monkeypatch):
    session = app_module.create_session(game_type='pvp')
    session['game_type'] = 'ai'
    session['default_player_color'] = app_module.chess.WHITE
    app_module.game_sessions['two-stage'] = session
    calls = []
    def ai_move(color):
        calls.append(color)
        session['game'].board.push_uci('e7e5')
        return 'e7e5'
    monkeypatch.setattr(session['game'], 'ai_move', ai_move)
    response = client.post('/api/game/make_move', json={'matchId':'two-stage','move':'e2e4','deferAi':True})
    assert response.status_code == 200
    assert response.json['ai_pending'] and len(response.json['moves']) == 1
    assert not calls
    reply = client.post('/api/game/ai_reply', json={'matchId':'two-stage'})
    assert reply.status_code == 200 and len(reply.json['moves']) == 2
    duplicate = client.post('/api/game/ai_reply', json={'matchId':'two-stage'})
    assert duplicate.json['board'] == reply.json['board']
    assert len(calls) == 1


def test_private_match_chat(client):
    data = dict(matchId='chat-test', gameType='pvp', playerId='a', playerColor='white')
    start = '/api/game/start_new_game'
    token = client.post(start, json=data).json['chatToken']
    assert token and client.post(start, json=data).json['chatToken'] is None
    other = dict(data, playerId='b', playerColor='black')
    second = client.post(start, json=other).json['chatToken']
    chat = '/api/game/chat'
    assert client.post(chat, json=dict(other, token=token)).status_code == 403
    assert client.post(chat, json=dict(data, token=token, message='Salut')).status_code == 200
    assert client.post(chat, json=dict(data, token=token, message='spam')).status_code == 429
    assert client.post(chat, json=dict(other, token=second)).json['messages'][0]['text'] == 'Salut'


def test_game_review_only_after_finish(client, monkeypatch):
    from core import move_quality
    monkeypatch.setattr(move_quality, 'review_async', lambda *args, **kw: dict(
        category='good', white_cp=32, best={'san':'e4'}, loss_cp=10))
    data = dict(matchId='review', gameType='pvp', playerId='a', playerColor='white')
    client.post('/api/game/start_new_game', json=data)
    board = app_module.game_sessions['review']['game'].board
    board.push_uci('f2f3')
    url = '/api/game/get_board?matchId=review&evaluation=1'
    assert client.get(url).json['moves'][0]['quality'] == dict(category='good', loss_cp=10)
    for move in ('e7e5', 'g2g4', 'd8h4'):
        board.push_uci(move)
    assert board.is_checkmate()
    assert client.get(url).json['moves'][0]['quality']['best']['san'] == 'e4'
