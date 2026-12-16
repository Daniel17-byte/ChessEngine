"""Versioned JSON snapshots. Replay keeps repetition and undo history intact."""
import hashlib
import json
import os

import chess
import redis


def key(match_id):
    return "chess:game:v1:" + hashlib.sha256(match_id.encode()).hexdigest()


class GameStore:
    def __init__(self):
        url = os.getenv("CHESS_REDIS_URL")
        self.client = redis.Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2) if url else None

    def save(self, match_id, state):
        if self.client is None:
            return
        game = state["game"]
        bot = game.ai_white or game.ai_black
        data = {field: state[field] for field in (
            "game_type", "default_player_color", "player_colors", "created_at")}
        data["chat_tokens"] = state.get("chat_tokens", {})
        data.update(root=game.board.root().fen(), moves=[m.uci() for m in game.board.move_stack])
        if bot:
            data.update(model_id=bot.model_id, ai_strategy=bot.default_strategy,
                        opening=bot.opening_config)
        self.client.set(key(match_id), json.dumps(data), ex=7 * 86400)

    def load(self, match_id, create):
        if self.client is None:
            return None
        raw = self.client.get(key(match_id))
        if raw is None:
            return None
        data = json.loads(raw)
        board = chess.Board(data["root"])
        for move in data["moves"]:
            board.push_uci(move)
        state = create(data["game_type"], data["default_player_color"],
                       **{k: data[k] for k in ("model_id", "ai_strategy") if k in data})
        state.update(chat_tokens=data.get("chat_tokens", {}), player_colors=data["player_colors"], created_at=data["created_at"])
        game = state["game"]
        game.board = board
        if "opening" in data:
            (game.ai_white or game.ai_black).opening_config = tuple(data["opening"])
        return state
