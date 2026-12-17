import os
import uuid

import pytest
import api.app as api
from runtime.game_store import key


@pytest.mark.skipif(not os.getenv("CHESS_TEST_REDIS_URL"), reason="requires disposable Redis")
@pytest.mark.parametrize("kind", ["ai", "pvp"])
def test_resume_and_notify(monkeypatch, kind):
    import redis
    monkeypatch.setattr(api, "valid_ticket", lambda *args: True)
    db = redis.Redis.from_url(os.environ["CHESS_TEST_REDIS_URL"])
    monkeypatch.setattr(api.game_store, "client", db)
    match = uuid.uuid4().hex
    client = api.app.test_client()
    socket = api.socketio.test_client(api.app, namespace="/games")
    try:
        socket.emit("subscribe", match, namespace="/games")
        api.notify_game("unrelated")
        assert not socket.get_received("/games")
        data = dict(matchId=match, playerId="one", gameType=kind, playerColor="white")
        started = client.post("/api/game/start_new_game", json=data)
        assert started.status_code == 200
        data['token'] = started.json['chatToken']
        if kind == "pvp":
            assert client.post("/api/game/start_new_game", json=dict(data, playerId="two", playerColor="black")).status_code == 200
        socket.get_received("/games")
        result = client.post("/api/game/make_move", json=dict(data, move="e2e4", deferAi=True))
        assert result.status_code == 200
        assert socket.get_received("/games")[0]["name"] == "board_changed"
        previous = api.game_sessions.pop(match)
        recovered = client.get("/api/game/get_board", query_string={"matchId": match}).get_json()
        assert recovered["board"] == result.get_json()["board"]
        assert recovered["last_move"] == "e2e4"
        assert api.game_sessions[match]["player_colors"] == previous["player_colors"]
        if kind == "ai":
            assert api.game_sessions[match]["game"].ai_black.model_id == previous["game"].ai_black.model_id
    finally:
        socket.disconnect(namespace="/games")
        db.delete(key(match))
        api.game_sessions.pop(match, None)
