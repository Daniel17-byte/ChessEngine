"""Opt-in smoke test against the real gateway and AI server; creates unique matches."""
import json
import uuid
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import chess

BASE = "http://127.0.0.1:8080/api/game/"


def request(route, payload=None, expected=200):
    body = json.dumps(payload).encode() if payload is not None else None
    req = Request(BASE + route, data=body, headers={"Content-Type": "application/json"})
    try:
        response = urlopen(req, timeout=30)
    except HTTPError as error:
        response = error
    with response:
        data = json.load(response)
        assert response.status == expected, (route, response.status, data)
        return data


def main():
    match = "integration-" + uuid.uuid4().hex
    for player, color in [("w", "white"), ("b", "black")]:
        request("start_new_game", dict(gameType="pvp", matchId=match, playerId=player, playerColor=color))
    request("start_new_game", dict(gameType="pvp", matchId=match, playerId="intruder", playerColor="white"), 409)
    request("make_move", dict(matchId=match, playerId="w", move="xxxx"), 400)
    request("make_move", dict(matchId=match, playerId="b", move="e7e5"), 400)
    board = chess.Board()
    for player, move in [("w", "f2f3"), ("b", "e7e5"), ("w", "g2g4"), ("b", "d8h4")]:
        result = request("make_move", dict(matchId=match, playerId=player, move=move))
        board.push_uci(move)
        assert chess.Board(result["board"]) == board
    assert result["is_checkmate"]
    resumed = request("start_new_game", dict(gameType="pvp", matchId=match, playerId="w", playerColor="white"))
    assert resumed["board"] == result["board"]
    print("PASS: PvP registration, invalid/out-of-turn moves, full checkmate and reconnect")

    for color in ("white", "black"):
        ai_match = match + "-" + color
        data = request("start_new_game", dict(gameType="ai", playerColor=color, matchId=ai_match))
        board = chess.Board(data["board"])
        assert board.turn == (color == "white")
        assert board.ply() == (0 if color == "white" else 1)
        for _ in range(3):
            move = next(iter(board.legal_moves))
            data = request("make_move", dict(matchId=ai_match, move=move.uci()))
            board.push(move)
            reply = chess.Move.from_uci(data["ai_move"])
            assert reply in board.legal_moves
            board.push(reply)
            assert chess.Board(data["board"]) == board
            assert data["turn"] == color
        assert request("get_board?matchId=" + match)["is_checkmate"]
        print(f"PASS: real AI as opponent of {color}, three legal replies, match isolation")


if __name__ == "__main__":
    main()
