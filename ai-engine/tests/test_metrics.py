from types import SimpleNamespace

import pytest
from flask import Flask

from api.metrics import install_metrics


def test_metrics_are_bounded_and_do_not_change_moves():
    app = Flask(__name__)
    sessions = {"default": {}, "private-session": {}}
    move = install_metrics(app, sessions, "default", {"is_training": False}, {"running": True}, {"is_running": False})
    client = app.test_client()
    assert client.get("/healthz").status_code == 200
    assert client.get("/private-session").status_code == 404
    game = SimpleNamespace(ai_white=SimpleNamespace(model_id="private-weights", default_strategy="mcts"),
                           ai_move=lambda side: "e2e4")
    assert move(game, True) == "e2e4"
    game.ai_move = lambda side: 1 / 0
    with pytest.raises(ZeroDivisionError):
        move(game, True)
    payload = client.get("/metrics").text
    assert "private-" not in payload
    assert 'chess_http_requests_total{endpoint="unmatched",status="404"} 1.0' in payload
    assert 'chess_ai_move_seconds_count{model="other",strategy="mcts"} 2.0' in payload
    assert "chess_game_sessions 1.0" in payload
    assert "chess_ai_move_errors_total 1.0" in payload
    assert "chess_ai_moves_in_progress 0.0" in payload
    assert 'chess_job_running{kind="benchmark"} 1.0' in payload
