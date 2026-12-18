from config import paths as layout
from evaluation.benchmarks import admin_suite, postgame
from runtime.job_supervisor import atomic_json
from search.opening_book import settings as book_settings, OPTIONS as OPENINGS
from models.production_models import DEFAULT_MODEL, available_models, model_path
from functools import wraps
from api.metrics import install_metrics
from api.admin_auth import allowed_origin, install_admin_auth, admin_authorized
from models.model_registry import ModelRegistry
from runtime.job_supervisor import lock_file, locked, status as managed_status
from runtime.training_process import TrainingProcess
from runtime.training_runs import RunStore, datasets, now
from pathlib import Path
from flask import Flask, request, jsonify, session
import hmac
from secrets import compare_digest
from flask_socketio import SocketIO, emit, join_room, rooms, leave_room
from redis.exceptions import RedisError
from runtime.game_store import GameStore, key
from core.game import Game
import chess
from core.chess_ai import ChessAI, PLAY_STRATEGIES
import json
import threading
from datetime import datetime
import subprocess
import sys
import os
import re
import shutil
import time

ENGINE_ROOT = layout.ROOT
run_store = RunStore(layout.OUTPUTS / "training_runs")
model_registry = ModelRegistry(ENGINE_ROOT)
training_process = TrainingProcess()
benchmark_process = TrainingProcess()
benchmark_store = RunStore(layout.OUTPUTS / "benchmark_runs")
benchmark_state = {"running": False, "id": None}
training_start_lock = threading.Lock()
RESOURCE_LOCK = layout.OUTPUTS / "job_runtime" / "engine.lock"

app = Flask(__name__)
install_admin_auth(app)
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024


@app.before_request
def validate_api_request():
    if not request.path.startswith('/api/'):
        return
    if not allowed_origin(request.headers.get('Origin'), request.environ):
        return jsonify(error="Untrusted origin"), 403
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
        if request.headers.get('Sec-Fetch-Site') == 'cross-site':
            return jsonify(error="Cross-site request denied"), 403
        if request.get_data() and not isinstance(request.get_json(silent=True), dict):
            return jsonify(error="Expected JSON object"), 400
        data = request.get_json(silent=True) or {}
        for field in ('playerId', 'matchId'):
            value = data.get(field)
            if value is not None and (type(value) not in (str, int) or not 1 <= len(str(value)) <= 128):
                return jsonify(error="Invalid identifier"), 400


def valid_ticket(match_id, player, color, ticket):
    key = app.config.get('PROGRESS_SECRET', b'')
    if len(key) < 32 or not isinstance(ticket, str) or not re.fullmatch(r'[0-9]{13}[.][0-9a-f]{64}', ticket):
        return False
    issued, signature = ticket.split('.')
    if abs(time.time() * 1000 - int(issued)) > 30000:
        return False
    message = f'seat:{match_id}:{player}:{color}:{issued}'.encode()
    return compare_digest(hmac.digest(key, message, 'sha256').hex(), signature)


def seat_authorized(state, player, token):
    expected = state.get('chat_tokens', {}).get(str(player))
    return bool(expected and isinstance(token, str) and compare_digest(expected.encode(), token.encode()))


socketio = SocketIO(app, cors_allowed_origins=allowed_origin, async_mode="threading")

def disconnect_admin_session(admin_id):
    participants = list(socketio.server.manager.get_participants('/', 'admin:' + admin_id))
    for sid, _ in participants:
        socketio.server.disconnect(sid, namespace='/')


app.config['ADMIN_DISCONNECT'] = disconnect_admin_session


DEFAULT_SESSION_ID = "default"
SESSION_TTL_SECONDS = int(os.getenv("GAME_SESSION_TTL_SECONDS", "1800"))
SESSION_CLEANUP_INTERVAL_SECONDS = int(os.getenv("GAME_SESSION_CLEANUP_INTERVAL_SECONDS", "60"))
session_lock = threading.Lock()
last_session_cleanup_ts = 0.0


def create_session(game_type="ai", player_color=chess.WHITE, ai_strategy="model", model_id=DEFAULT_MODEL):
    now = time.time()
    ai_white = ChessAI(shared_inference=True, is_white=True, default_strategy=ai_strategy, model_id=model_id) if game_type == "ai" and player_color == chess.BLACK else None
    ai_black = ChessAI(shared_inference=True, is_white=False, default_strategy=ai_strategy, model_id=model_id) if game_type == "ai" and player_color == chess.WHITE else None
    return {
        "game": Game(ai_white, ai_black),
        "move_lock": threading.RLock(),
        "game_type": game_type,
        "default_player_color": player_color,
        "player_colors": {},
        "created_at": now,
        "last_accessed": now,
    }


game_sessions = {
    DEFAULT_SESSION_ID: create_session(),
}


def resolve_match_id(data=None):
    if data and data.get("matchId") is not None:
        return str(data.get("matchId"))
    query_match_id = request.args.get("matchId")
    if query_match_id:
        return str(query_match_id)
    return DEFAULT_SESSION_ID



game_store = GameStore()


@app.get('/readyz')
def readiness():
    try:
        if game_store.client is not None:
            game_store.client.ping()
    except RedisError:
        return jsonify(status="DOWN"), 503
    return jsonify(status="UP")


match_locks = [threading.RLock() for _ in range(256)]


@socketio.on("subscribe", namespace="/games")
def subscribe_game(identifier):
    if not isinstance(identifier, str) or not 0 < len(identifier) <= 256:
        return False
    for room in rooms():
        if room != request.sid:
            leave_room(room)
    join_room(key(identifier))
    return True


def notify_game(identifier):
    socketio.emit("board_changed", {}, to=key(identifier), namespace="/games")


def get_session(match_id, create_if_missing=False):
    global last_session_cleanup_ts

    now = time.time()
    with session_lock:
        if now - last_session_cleanup_ts >= SESSION_CLEANUP_INTERVAL_SECONDS:
            cleanup_expired_sessions(now)
            last_session_cleanup_ts = now

        session = game_sessions.get(match_id)
        if session:
            session["last_accessed"] = now
            return session

    restored = game_store.load(match_id, create_session)
    if restored is None and create_if_missing:
        restored = create_session()
    if restored is not None:
        with session_lock:
            return game_sessions.setdefault(match_id, restored)
    return None


def cleanup_expired_sessions(now=None):
    if now is None:
        now = time.time()

    stale_match_ids = []
    for match_id, session in game_sessions.items():
        if match_id == DEFAULT_SESSION_ID:
            continue
        last_accessed = session.get("last_accessed", session.get("created_at", now))
        if now - last_accessed > SESSION_TTL_SECONDS:
            stale_match_ids.append(match_id)

    for match_id in stale_match_ids:
        game_sessions.pop(match_id, None)

    if stale_match_ids:
        print(f"🧹 Cleaned {len(stale_match_ids)} expired game session(s): {stale_match_ids}")

    return stale_match_ids


def resolve_player_color_for_session(session, player_id=None):
    if player_id and player_id in session["player_colors"]:
        return session["player_colors"][player_id]
    return session["default_player_color"]

# Training state
training_state = {
    "is_training": False,
    "strategy": None,
    "epochs": 0,
    "max_epochs": 0,
    "games_played": 0,
    "wins_white": 0,
    "wins_black": 0,
    "draws": 0,
    "loss_value": 0.0,
    "accuracy": 0.0,
    "start_time": None,
    "current_status": "idle"
}

def emit_training_status():
    """Broadcast training state to all connected WebSocket clients"""
    socketio.emit("training_status", training_state)

# ELO estimation state
elo_stop_requested = threading.Event()
ELO_MAX_PLIES = 150
elo_state = {
    "is_running": False,
    "current_level": 0,
    "max_level": 10,
    "games_per_level": 20,
    "current_game": 0,
    "results": {},
    "estimated_elo": None,
    "status": "idle"
}

measured_move = install_metrics(app, game_sessions, DEFAULT_SESSION_ID, training_state, benchmark_state, elo_state)


def emit_elo_status():
    """Broadcast ELO estimation state to all connected WebSocket clients"""
    socketio.emit("elo_status", elo_state)

def friendly_strategy(name):
    """Convert strategy ID to display name"""
    return {"model": "Danibot", "stockfish": "Stockfish", "random": "Random"}.get(name, name)


def synchronized_game(handler):
    @wraps(handler)
    def wrapped(*args, **kwargs):
        data = request.get_json(silent=True) or {}
        match_id = resolve_match_id(data)
        with match_locks[hash(match_id) % len(match_locks)]:
            try:
                state = get_session(match_id)
                with state["move_lock"] if state else threading.RLock():
                    response = app.make_response(handler(*args, **kwargs))
                    if request.method == "POST" and response.status_code < 300:
                        if handler.__name__ == "ai_reply" and not response.get_json().get("ai_move"):
                            return response
                        state = game_sessions.get(match_id)
                        if state:
                            if match_id != DEFAULT_SESSION_ID:
                                game_store.save(match_id, state)
                            notify_game(match_id)
                    return response
            except RedisError:
                app.logger.exception("Game storage unavailable")
                if match_id != DEFAULT_SESSION_ID:
                    with session_lock:
                        game_sessions.pop(match_id, None)
                return jsonify(error="Game storage unavailable. Reconnect to verify the position."), 503
    return wrapped


def game_history(game, *, evaluation=False):
    from core.move_quality import review_async
    snapshot = game.board.copy()
    finished = snapshot.is_game_over()
    board = snapshot.root()
    moves = []
    for move in snapshot.move_stack:
        quality = review_async(board, move, detailed=finished or evaluation)
        if not finished:
            allowed = ('category', 'loss_cp', 'white_cp') if evaluation else ('category', 'loss_cp')
            quality = {k: v for k, v in quality.items() if k in allowed}
        entry = {'uci': move.uci(), 'san': board.san(move),
                 'color': 'white' if board.turn else 'black',
                 'before_fen': board.fen(), 'quality': quality}
        board.push(move)
        entry.update(fen=board.fen(), is_check=board.is_check())
        moves.append(entry)
    return {'moves': moves, 'last_move': moves[-1]['uci'] if moves else None}


@app.route('/api/game/undo', methods=['POST'])
@synchronized_game
def undo_move():
    data = request.get_json(silent=True) or {}
    match_id = resolve_match_id(data)
    session = get_session(match_id)
    if session is None:
        return jsonify({'error': 'Match session not found'}), 404
    if session['game_type'] != 'ai':
        return jsonify({'error': 'Undo is only available against AI'}), 403
    game = session['game']
    if game.is_game_over():
        return jsonify({'error': 'This game has ended. Start a new game to practice.'}), 409
    color = session['default_player_color']
    # Undo through the last human ply, keeping the AI opening when playing black.
    count = 0
    for move in reversed(game.board.move_stack):
        count += 1
        mover = game.board.turn if count % 2 == 0 else not game.board.turn
        if mover == color:
            break
    else:
        return jsonify({'error': 'No player move to undo'}), 409
    for _ in range(count):
        game.board.pop()
    return jsonify({'board': game.get_board_fen(), **game_history(game),
                    'turn': 'white' if game.board.turn else 'black',
                    'is_check': game.board.is_check(), 'is_checkmate': False,
                    'is_stalemate': False, 'is_insufficient_material': False})


@app.route('/api/game/set_player_color', methods=['POST'])
@synchronized_game
def set_player_color():
    """Set which color the player is playing as"""
    data = request.get_json(silent=True) or {}
    color = data.get('color', 'white')
    player_id = data.get('playerId')
    match_id = resolve_match_id(data)
    player_color = chess.WHITE if color == 'white' else chess.BLACK

    session = get_session(match_id, create_if_missing=True)
    if session['game_type'] == 'pvp':
        return jsonify({'error': 'Join PvP using start_new_game'}), 409
    session['default_player_color'] = player_color
    if player_id:
        session['player_colors'][str(player_id)] = player_color

    print(f"🎮 Player color set to: {color.upper()} (matchId={match_id})")
    return jsonify({'message': f'Player is now playing as {color.upper()}', 'matchId': match_id})

@app.route('/api/game/get_board', methods=['GET'])
@synchronized_game
def get_board():
    match_id = resolve_match_id()
    session = get_session(match_id, create_if_missing=(match_id == DEFAULT_SESSION_ID))
    if session is None:
        return jsonify({'error': 'Match session not found', 'matchId': match_id}), 404

    game = session['game']
    return jsonify({
        'ai_pending': (session['game_type'] == 'ai' and
                       game.board.turn != session['default_player_color'] and not game.is_game_over()),
        'matchId': match_id,
        'board': game.get_board_fen(), **game_history(game, evaluation=(
            session['game_type'] == 'ai' and request.args.get('evaluation') == '1')),
        'turn': 'white' if game.board.turn == chess.WHITE else 'black',
        'is_check': game.board.is_check(),
        'is_checkmate': game.board.is_checkmate(),
        'is_stalemate': game.board.is_stalemate(),
        'is_insufficient_material': game.board.is_insufficient_material()
    })

@app.route('/api/game/make_move', methods=['POST'])
@synchronized_game
def make_move():
    print("\n==============================")
    print("🔵 [API] POST /make_move")

    data = request.get_json(silent=True) or {}
    move = data.get('move')
    player_id = data.get('playerId')
    match_id = resolve_match_id(data)
    session = get_session(match_id, create_if_missing=(match_id == DEFAULT_SESSION_ID))

    if session is None:
        return jsonify({'error': 'Match session not found', 'matchId': match_id}), 404

    game = session['game']
    player_color = resolve_player_color_for_session(session, str(player_id) if player_id else None)

    if session['game_type'] == 'pvp' and not player_id:
        return jsonify({'error': 'playerId is required for PvP moves', 'matchId': match_id}), 400

    if session['game_type'] == 'pvp' and player_id and str(player_id) not in session['player_colors']:
        return jsonify({'error': 'Player is not registered for this match', 'matchId': match_id}), 403

    # Validate move format
    if not isinstance(move, str) or len(move) not in (4, 5):
        print("❌ No move provided or invalid format.")
        return jsonify({'error': 'No move provided'}), 400

    try:
        chess_move = chess.Move.from_uci(move)
    except ValueError:
        return jsonify({'error': 'Invalid UCI move', 'board': game.get_board_fen()}), 400

    if session['game_type'] == 'pvp' and not seat_authorized(session, player_id, data.get('token')):
        return jsonify(error="Player token required"), 403

    # Check if it's player's turn for this session/player
    if game.board.turn != player_color:
        print(f"❌ Not player's turn! Current turn: {'WHITE' if game.board.turn == chess.WHITE else 'BLACK'}")
        return jsonify({
            'error': "It's not your turn!",
            'board': game.get_board_fen(), **game_history(game),
            'turn': 'white' if game.board.turn == chess.WHITE else 'black'
        }), 400


    print(f"➡️  Player move received: {move}")

    try:
        chess_move = chess.Move.from_uci(move)
        if chess_move not in game.board.legal_moves:
            print("❌ Move is not legal.")
            return jsonify({'error': 'Illegal move', 'board': game.get_board_fen()}), 400

        success, move_info = game.make_move(move, include_state=False, compute_reward=False)
        print(f"✅ Player move valid: {success}")

        if not success:
            print(f"❌ Invalid move attempted: {move_info}")
            print("==============================")
            return jsonify({'error': move_info if isinstance(move_info, str) else 'Invalid move', 'board': game.get_board_fen()}), 400

        # PvP mode does not auto-play an AI move.
        if session['game_type'] == 'pvp' or data.get('deferAi') is True:
            print("==============================")
            return jsonify({
                'matchId': match_id,
                'board': game.get_board_fen(), **game_history(game),
                'result': 'Move successful',
                'ai_pending': session['game_type'] == 'ai' and not game.is_game_over(),
                'turn': 'white' if game.board.turn == chess.WHITE else 'black',
                'is_check': game.board.is_check(),
                'is_checkmate': game.board.is_checkmate(),
                'is_stalemate': game.board.is_stalemate(),
                'is_insufficient_material': game.board.is_insufficient_material()
            })

        # After player move in AI mode, check if AI should move
        if not game.is_game_over():
            # Determine which AI should move
            ai_color = chess.BLACK if player_color == chess.WHITE else chess.WHITE

            if ai_color == chess.BLACK and game.ai_black:
                ai_move = measured_move(game, chess.BLACK)
                print(f"🤖 AI (Black) moved: {ai_move}")
            elif ai_color == chess.WHITE and game.ai_white:
                ai_move = measured_move(game, chess.WHITE)
                print(f"🤖 AI (White) moved: {ai_move}")
            else:
                ai_move = None

            print("==============================")
            return jsonify({
                'matchId': match_id,
                'board': game.get_board_fen(), **game_history(game),
                'result': 'Move successful',
                'ai_move': ai_move,
                'turn': 'white' if game.board.turn == chess.WHITE else 'black',
                'is_check': game.board.is_check(),
                'is_checkmate': game.board.is_checkmate(),
                'is_stalemate': game.board.is_stalemate(),
                'is_insufficient_material': game.board.is_insufficient_material()
            })
        else:
            print("🏁 Game is over!")
            print("==============================")
            return jsonify({
                'matchId': match_id,
                'board': game.get_board_fen(), **game_history(game),
                'result': 'Game over',
                'turn': 'white' if game.board.turn == chess.WHITE else 'black',
                'is_check': game.board.is_check(),
                'is_checkmate': game.board.is_checkmate(),
                'is_stalemate': game.board.is_stalemate(),
                'is_insufficient_material': game.board.is_insufficient_material()
            })
    except Exception as e:
        print(f"🔥 Exception occurred: {e}")
        print("==============================")
        return jsonify({'error': str(e), 'board': game.get_board_fen(), **game_history(game), 'matchId': match_id}), 500

@app.route('/api/game/ai_reply', methods=['POST'])
@synchronized_game
def ai_reply():
    data = request.get_json(silent=True) or {}
    match_id = resolve_match_id(data)
    session = get_session(match_id, create_if_missing=False)
    if session is None:
        return jsonify({'error': 'Match session not found'}), 404
    if session['game_type'] != 'ai':
        return jsonify({'error': 'AI replies are only available in computer games'}), 409
    game = session['game']
    ai_move = None
    # Duplicate/retried requests cannot make a second move on the player's turn.
    if not game.is_game_over() and game.board.turn != session['default_player_color']:
        ai_move = measured_move(game, game.board.turn)
    return jsonify({'matchId': match_id, 'board': game.get_board_fen(), **game_history(game),
                    'ai_move': ai_move, 'turn': 'white' if game.board.turn else 'black',
                    'is_check': game.board.is_check(), 'is_checkmate': game.board.is_checkmate(),
                    'is_stalemate': game.board.is_stalemate(),
                    'is_insufficient_material': game.board.is_insufficient_material()})


from api.progress import register_progress
register_progress(app)
from api.study_routes import register_study_routes
register_study_routes(app, lambda: game_sessions, session_lock, notify_game)


@app.route('/api/game/reset', methods=['POST'])
@synchronized_game
def reset():
    data = request.get_json(silent=True) or {}
    match_id = resolve_match_id(data)
    session = get_session(match_id, create_if_missing=(match_id == DEFAULT_SESSION_ID))
    if session is None:
        return jsonify({'error': 'Match session not found', 'matchId': match_id}), 404

    if session['game_type'] == 'pvp':
        return jsonify(error="Start a new match instead of resetting PvP"), 403
    game = session['game']
    game.reset()
    return jsonify({
        'message': 'Board reset',
        'matchId': match_id,
        'board': game.get_board_fen(), **game_history(game),
        'turn': 'white' if game.board.turn == chess.WHITE else 'black',
        'is_check': game.board.is_check(),
        'is_checkmate': game.board.is_checkmate(),
        'is_stalemate': game.board.is_stalemate(),
        'is_insufficient_material': game.board.is_insufficient_material()
    })

@app.route('/api/game/models', methods=['GET', 'POST'])
@synchronized_game
def game_models():
    data = request.get_json(silent=True) or {} if request.method == 'POST' else {}
    if not isinstance(data, dict):
        return jsonify(error='Expected object'), 400
    session = get_session(resolve_match_id(data))
    if session is None:
        return jsonify(error='Game not found'), 404
    with session['move_lock']:
        game = session['game']
        bot = game.ai_white or game.ai_black
        if request.method == 'POST':
            if bot is None or session['game_type'] != 'ai':
                return jsonify(error='Only AI games support model selection'), 400
            strategy = data.get('strategy', bot.default_strategy)
            if strategy not in PLAY_STRATEGIES:
                return jsonify(error='Invalid strategy'), 400
            try:
                config = book_settings(data, bot.opening_config)
                if data.get('modelId', bot.model_id) != bot.model_id:
                    bot.change_model(data['modelId'])
                bot.opening_config = config
            except (ValueError, TypeError):
                return jsonify(error='Invalid or unavailable model'), 400
            except Exception:
                app.logger.exception('Failed to load production model')
                return jsonify(error='Model could not be loaded; previous model retained'), 503
            if strategy != bot.default_strategy:
                bot.mcts.reset_tree()
            bot.default_strategy = strategy
        opening, count = bot.opening_config if bot else ('auto', 8)
        return jsonify(models=available_models(), defaultModel=DEFAULT_MODEL,
                       openings=OPENINGS, opening=opening, bookMoves=count,
                       activeModel=bot.model_id if bot else None,
                       strategy=bot.default_strategy if bot else None)

@app.route('/api/game/start_new_game', methods=['POST'])
@synchronized_game
def start_new_game():
    """Start a new game with specified settings."""
    data = request.get_json(silent=True) or {}
    game_type = data.get('gameType', 'ai')
    color = data.get('playerColor', 'white')
    ai_strategy = data.get('aiStrategy', 'model')  # "model" = Danibot, "stockfish" = Stockfish
    player_id = data.get('playerId')
    match_id = resolve_match_id(data)
    model_id = data.get('modelId', DEFAULT_MODEL)
    try:
        model_path(model_id)
        config = book_settings(data)
    except (ValueError, TypeError):
        return jsonify(error='Invalid or unavailable model'), 400

    if game_type not in ('ai', 'pvp'):
        return jsonify({'error': 'Invalid game type'}), 400
    if game_type == 'pvp' and not player_id:
        return jsonify({'error': 'playerId is required for PvP games'}), 400

    # Validate player color from request
    if color not in ['white', 'black']:
        return jsonify({'error': 'Invalid player color'}), 400

    if game_type == 'pvp' and not valid_ticket(match_id, player_id, color, data.get('ticket')):
        return jsonify(error='Valid matchmaking ticket required'), 403

    # Validate AI strategy
    if ai_strategy not in (*PLAY_STRATEGIES, 'stockfish'):
        ai_strategy = 'model'

    # Set player color dynamically based on request
    player_color = chess.WHITE if color == 'white' else chess.BLACK
    print(f"🎮 Starting new game. Player color: {color.upper()}, Game type: {game_type.upper()}, AI: {ai_strategy}, matchId={match_id}")

    with session_lock:
        now = time.time()
        existing = game_sessions.get(match_id)
        if existing and existing.get('game_type') == 'pvp' and game_type != 'pvp':
            return jsonify(error='Match already in use'), 409
        if game_type == 'pvp' and existing and existing.get('game_type') == 'pvp':
            session = existing
            registered = session['player_colors']
            if str(player_id) in registered and registered[str(player_id)] != player_color:
                return jsonify({'error': 'Player color cannot change during a match'}), 409
            if any(owner != str(player_id) and seat == player_color for owner, seat in registered.items()):
                return jsonify({'error': 'Player color is already occupied'}), 409
        else:
            session = create_session(game_type=game_type, player_color=player_color, ai_strategy=ai_strategy, model_id=model_id)
            if game_type == 'ai':
                player = session['game'].ai_white or session['game'].ai_black
                player.opening_config = config
            game_sessions[match_id] = session

        session['game_type'] = game_type
        session['default_player_color'] = player_color
        session['last_accessed'] = now
        if player_id:
            session['player_colors'][str(player_id)] = player_color

    game = session['game']

    # If player is black, AI (white) needs to make the first move
    ai_first_move = None
    if game_type == 'ai' and player_color == chess.BLACK and game.ai_white is not None:
        ai_first_move = measured_move(game, chess.WHITE)
        print(f"🤖 AI (White) made first move: {ai_first_move}")

    chat_token = None
    if game_type == 'pvp':
        import secrets
        tokens = session.setdefault('chat_tokens', {})
        if str(player_id) not in tokens:
            chat_token = tokens[str(player_id)] = secrets.token_urlsafe(32)
    return jsonify({
        'chatToken': chat_token,
        'message': 'New game started',
        'matchId': match_id,
        'playerColor': color,
        'gameType': game_type,
        'board': game.get_board_fen(), **game_history(game),
        'ai_move': ai_first_move,
        'turn': 'white' if game.board.turn == chess.WHITE else 'black'
    })

@app.route('/api/game/chat', methods=['POST'])
def match_chat():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Invalid request"), 400
    match_id = resolve_match_id(data)
    state = get_session(match_id)
    if not state or state['game_type'] != 'pvp':
        return jsonify(error="Unknown match"), 404
    player = str(data.get('playerId'))
    with state['move_lock']:
        if not seat_authorized(state, player, data.get('token')):
            return jsonify(error="Chat unavailable"), 403
        messages = state.setdefault('chat', [])
        if 'message' in data:
            message = data['message']
            if not isinstance(message, str) or not 1 <= len(message.strip()) <= 240:
                return jsonify(error="Invalid message"), 400
            color = 'white' if state['player_colors'][player] else 'black'
            now = time.time()
            if any(m['color'] == color and now - m['time'] < 1 for m in messages):
                return jsonify(error="Wait one second"), 429
            messages.append(dict(color=color, time=now, text=message.strip()))
            del messages[:-50]
        return jsonify(messages=messages)


def recovered_metric_events(directory):
    """Read only complete events from a bounded tail of the durable log."""
    try:
        with (directory / 'process.log').open('rb') as log:
            size = log.seek(0, 2)
            offset = max(0, size - 1024 * 1024)
            log.seek(offset)
            if offset:
                log.readline()  # The tail may start inside an event.
            data = log.read()
    except OSError:
        return []
    events = []
    for line in data.splitlines(keepends=True):
        if not line.endswith(b'\n'):
            continue  # Writer may still be appending this event.
        try:
            event = json.loads(line)
            if (not isinstance(event, dict) or event.get('event') != 'training_metrics'
                    or event.get('phase') not in ('training', 'validation')
                    or type(event.get('epoch')) is not int or event['epoch'] < 1
                    or ('rows' in event and type(event['rows']) is not int)):
                continue
            json.dumps(event, allow_nan=False)
            events.append(event)
        except (ValueError, UnicodeError):
            continue
    return events


def recovered_runs(store, local_id):
    records = store.history(limit=None) if store is benchmark_store else store.history()
    for record in records:
        if record['status'] != 'running' or record['id'] == local_id:
            continue
        receipt = managed_status(store.root / record['id'])
        if receipt is None:
            record.update(status='unknown', message='Legacy worker cannot be recovered automatically')
            continue
        state = receipt['state']
        record['status'] = 'running' if state in ('starting', 'running') else state
        record['message'] = f"Recovered job: {record['status']}"
        if record['strategy'] == 'csv':
            record['metrics'] = store.recover_metrics(record['id'], recovered_metric_events(store.root / record['id']))
        if record['status'] != 'running':
            metrics = record.get('metrics', {})
            try:
                report = json.loads((store.root / record['id'] / 'report.json').read_text())
                metrics = report.get('summary', metrics)
            except (OSError, ValueError):
                pass
            store.update(record['id'], status=record['status'], message=record['message'],
                         metrics=metrics, finished_at=now())
            record['metrics'] = metrics
    return records


def stop_recovered(store, local_id):
    count = 0
    for record in recovered_runs(store, local_id):
        if record['status'] == 'running' and record['id'] != local_id:
            (store.root / record['id'] / 'stop.request').touch()
            count += 1
    return count


@app.route('/api/admin/training/status', methods=['GET'])
def get_training_status():
    """Get current training status"""
    if not training_state['is_training']:
        records = recovered_runs(run_store, training_state.get('run_id'))
        active = next((record for record in records if record['status'] == 'running'), None)
        if active:
            metrics = active.get('metrics', {})
            epoch = metrics.get('epoch', 0)
            completed_epochs = epoch if metrics.get('phase') == 'validation' else max(0, epoch - 1)
            return jsonify({**training_state, 'is_training': True, 'run_id': active['id'],
                            'strategy': active['strategy'], 'max_epochs': active['config']['epochs'],
                            'epochs': completed_epochs, 'metrics': metrics,
                            'start_time': active['started_at'],
                            'loss_value': metrics.get('loss', 0), 'accuracy': metrics.get('top1', 0),
                            'games_played': 0, 'wins_white': 0, 'wins_black': 0, 'draws': 0,
                            'current_status': f"Recovered job: {metrics.get('phase', 'running')} | epoch {epoch}/{active['config']['epochs']}"})
    return jsonify(training_state)

@app.route('/api/admin/training/start', methods=['POST'])
def start_training():
    with training_start_lock:
        return _start_training()

def _start_training(resume_record=None):
    """Start model training with specified strategy and parameters"""
    global training_state

    if training_state["is_training"] or benchmark_state["running"] or locked(RESOURCE_LOCK):
        return jsonify({'error': 'Training or benchmark already in progress'}), 409

    data = ({**resume_record["config"], "strategy": "csv"} if resume_record else request.get_json(silent=True))
    if not isinstance(data, dict):
        return jsonify({"error": "Expected a JSON object"}), 400
    strategy = data.get('strategy', 'mirror_match')
    epochs = data.get('epochs', 100)
    max_moves = data.get('max_moves', 80)
    white_strategy = data.get('white_strategy', 'model')
    black_strategy = data.get('black_strategy', 'model')
    fen_type = data.get('fen_type', 'from_scratch')

    if not isinstance(strategy, str) or strategy not in {'mirror_match', 'stockfish_trainer', 'archive_alpha', 'csv'}:
        return jsonify({'error': 'Unknown training strategy'}), 400
    if type(epochs) is not int or not 1 <= epochs <= 10000:
        return jsonify({'error': 'epochs must be an integer between 1 and 10000'}), 400
    if type(max_moves) is not int or not 1 <= max_moves <= 1000:
        return jsonify({'error': 'max_moves must be an integer between 1 and 1000'}), 400
    if strategy == 'mirror_match' and (white_strategy != 'model' or black_strategy != 'model' or fen_type != 'from_scratch'):
        return jsonify({'error': 'MCTS self-play supports model vs model from the standard starting position'}), 400
    mirror_config = {}
    if strategy == 'mirror_match':
        for name, default, low, high in [('workers', 0, 0, 128), ('worker_threads', 1, 1, 32)]:
            value = data.get(name, default)
            if type(value) is not int or not low <= value <= high:
                return jsonify({'error': f'{name} must be an integer between {low} and {high}'}), 400
            mirror_config[name] = value
    csv_config = None
    if strategy == 'csv':
        name = data.get('dataset')
        if not isinstance(name, str) or name not in {item['name'] for item in datasets(ENGINE_ROOT)}:
            return jsonify({'error': 'Select an available CSV dataset'}), 400
        batch_size = data.get('batch_size', 64)
        max_rows = data.get('max_rows')
        if type(batch_size) is not int or not 1 <= batch_size <= 2048:
            return jsonify({'error': 'batch_size must be between 1 and 2048'}), 400
        if max_rows is not None and (type(max_rows) is not int or not 1 <= max_rows <= 10000000):
            return jsonify({'error': 'max_rows must be between 1 and 10000000'}), 400
        device = data.get('device', 'auto')
        if device not in ('auto', 'cpu', 'mps', 'cuda'):
            return jsonify({'error': 'Invalid training device'}), 400
        csv_config = {'dataset': name, 'batch_size': batch_size, 'max_rows': max_rows, 'device': device}
    config = {'epochs': epochs, 'max_moves': max_moves, 'white_strategy': white_strategy,
              'black_strategy': black_strategy, 'fen_type': fen_type, **(csv_config or {}), **mirror_config}
    try:
        if resume_record:
            record = run_store.update(resume_record['id'], status='running', finished_at=None,
                                      message='Resuming checkpoint', resumed_at=now(),
                                      attempts=resume_record.get('attempts', 1) + 1)
            csv_config['resume'] = True
        else:
            record = run_store.create(strategy, config)
    except OSError:
        return jsonify({'error': 'Cannot persist training run; no process started'}), 500
    training_state['run_id'] = record['id']
    training_state['metrics'] = record.get('metrics', {}).copy()
    training_process.prepare(run_store.root / record["id"], RESOURCE_LOCK)

    training_state["is_training"] = True
    training_state["strategy"] = strategy
    training_state["epochs"] = 0
    training_state["max_epochs"] = epochs
    training_state["games_played"] = 0
    training_state["wins_white"] = 0
    training_state["wins_black"] = 0
    training_state["draws"] = 0
    training_state["loss_value"] = 0.0
    training_state["accuracy"] = 0.0
    training_state["start_time"] = datetime.now().isoformat()
    training_state["current_status"] = f"Starting {strategy} training with {friendly_strategy(white_strategy)} vs {friendly_strategy(black_strategy)}..."

    # Start training in background thread
    thread = threading.Thread(
        target=run_training,
        args=(strategy, epochs, max_moves, white_strategy, black_strategy, fen_type, csv_config)
    )
    thread.daemon = True
    try:
        thread.start()
    except Exception as exc:
        training_state['is_training'] = False
        training_state['current_status'] = f'Could not start worker: {exc}'
        run_store.update(record['id'], status='failed', finished_at=now(), message=training_state['current_status'])
        return jsonify({'error': training_state['current_status']}), 500

    return jsonify({
        'message': 'Training started',
        'strategy': strategy,
        'epochs': epochs,
        'max_moves': max_moves,
        'white_strategy': white_strategy,
        'black_strategy': black_strategy,
        'fen_type': fen_type,
        'status': training_state
    })

@app.route('/api/admin/training/stop', methods=['POST'])
def stop_training():
    """Stop training"""
    global training_state
    if not training_state["is_training"]:
        count = stop_recovered(run_store, training_state.get("run_id"))
        return jsonify({"message": f"Stop requested for {count} recovered jobs", "status": training_state})
    training_state["current_status"] = "Stopping training..."
    training_process.stop()
    emit_training_status()
    return jsonify({'message': 'Training stopped', 'status': training_state})

@app.route('/api/admin/training/logs', methods=['GET'])
def get_training_logs():
    """Get training logs"""
    try:
        with open(layout.OUTPUTS / 'logs/training_log.json', 'r') as f:
            logs = json.load(f)
        return jsonify({'logs': logs})
    except FileNotFoundError:
        return jsonify({'logs': []})

@app.route('/api/admin/strategies', methods=['GET'])
def get_strategies():
    """Get available training strategies"""
    return jsonify({
        'strategies': [
            {'id': 'csv', 'name': 'CSV supervised training', 'description': 'Train a new candidate from FEN/Move/Result data', 'recommended_epochs': 3},
            {
                'id': 'mirror_match',
                'name': 'Mirror Match',
                'description': 'Train two identical models against each other',
                'recommended_epochs': 100
            },
            {
                'id': 'stockfish_trainer',
                'name': 'Stockfish Trainer',
                'description': 'Train model by playing against Stockfish engine',
                'recommended_epochs': 50
            },
            {
                'id': 'archive_alpha',
                'name': 'Archive Alpha',
                'description': 'Train model from a database of real Lichess games (121K+ games)',
                'recommended_epochs': 3
            }
        ]
    })

def run_training(strategy, epochs, max_moves, white_strategy, black_strategy, fen_type, csv_config=None):
    """Run training in background"""
    global training_state
    outcome = "completed"
    try:
        if strategy == "csv":
            run_csv_training(epochs, csv_config)
        elif strategy == 'mirror_match':
            run_mirror_match_training(epochs, max_moves, white_strategy, black_strategy, fen_type)
        elif strategy == 'stockfish_trainer':
            run_stockfish_training(epochs)
        elif strategy == 'archive_alpha':
            run_archive_alpha_training(epochs)
        if not training_process.stop_requested.is_set():
            training_state["epochs"] = epochs
        # Only set completed if no exception occurred
        training_state["current_status"] = "Training stopped by user" if training_process.stop_requested.is_set() else "Training completed"
    except Exception as e:
        outcome = "failed"
        training_state["current_status"] = "Training stopped by user" if training_process.stop_requested.is_set() else f"Error: {str(e)}"
    finally:
        training_process.finish()
        if training_state.get('run_id'):
            try:
                run_store.update(training_state['run_id'],
                    status='stopped' if training_process.stop_requested.is_set() else outcome,
                    finished_at=now(), message=training_state['current_status'],
                    metrics=training_state.get('metrics', {}))
            except OSError as exc:
                training_state['current_status'] += f"; history save failed: {exc}"
        training_state["is_training"] = False
        emit_training_status()

@app.route('/api/admin/benchmarks', methods=['GET'])
def get_benchmarks():
    records = recovered_runs(benchmark_store, benchmark_state['id'])
    previous = {}
    for run in reversed(records):
        if run['strategy'] != admin_suite.KIND:
            continue
        if run['status'] == 'running':
            try:
                report = json.loads((benchmark_store.root / run['id'] / 'report.json').read_text())
                run['metrics'] = report['summary']
            except (OSError, ValueError, KeyError):
                pass
        metrics = run['metrics']
        if run['status'] == 'completed' and metrics.get('done') == run['config']['total']:
            key = (json.dumps(run['config'], sort_keys=True), metrics['suiteHash'], metrics['judgeName'])
            if key in previous:
                run['previous'] = previous[key]['id']
            previous[key] = run
    return jsonify(running=benchmark_state['running'] or any(r['status'] == 'running' for r in records),
                   runs=records, models=available_models(), recentCount=len(postgame.snapshot()))


@app.route('/api/admin/benchmarks/<run_id>/report', methods=['GET'])
def get_benchmark_report(run_id):
    try:
        benchmark_store.read(run_id)
        return jsonify(json.loads((benchmark_store.root / run_id / 'report.json').read_text()))
    except (OSError, ValueError):
        return jsonify({'error': 'Report is not available yet'}), 404


@app.route('/api/admin/benchmarks/start', methods=['POST'])
def start_benchmark():
    with training_start_lock:
        if training_state['is_training'] or benchmark_state['running'] or locked(RESOURCE_LOCK):
            return jsonify({'error': 'Training or benchmark already in progress'}), 409
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'error': 'Expected a JSON object'}), 400
        if elo_state['is_running']:
            return jsonify(error='Elo estimation already in progress'), 409
        if data.get('kind') == admin_suite.KIND:
            try:
                config = admin_suite.settings(data)
                if config['suite'] == 'recent':
                    rows = postgame.snapshot()
                    if postgame.fingerprint(rows) != config['snapshot']:
                        return jsonify(error='New review received, retry benchmark'), 409
                record = benchmark_store.create(admin_suite.KIND, config)
                if config['suite'] == 'recent':
                    try:
                        atomic_json(benchmark_store.root / record['id'] / 'positions.json', rows)
                    except OSError:
                        benchmark_store.update(record['id'], status='failed', finished_at=now())
                        raise
            except (OSError, ValueError) as exc:
                return jsonify(error=str(exc)), 400
        else:
            pairs, max_plies = data.get('pairs', 4), data.get('max_plies', 200)
            variant = data.get('variant', 'best')
            mode = data.get('mode', 'policy')
            simulations = data.get('simulations', 64)
            if mode not in ('policy', 'mcts') or type(simulations) is not int or not 1 <= simulations <= 256:
                return jsonify({'error': 'Invalid search mode or simulation budget'}), 400
            if type(pairs) is not int or not 1 <= pairs <= 12 or type(max_plies) is not int or not 1 <= max_plies <= 400 or variant not in ('best', 'final'):
                return jsonify({'error': 'Invalid benchmark settings'}), 400
            try:
                run = run_store.read(data.get('run_id'))
                if run['strategy'] != 'csv' or run['status'] != 'completed':
                    return jsonify({'error': 'Choose a completed CSV run'}), 409
                model_registry.verify_training_mapping(run_store.root / run['id'] / 'resume.pt')
                source = run_store.root / run['id'] / ('model_best.pth' if variant == 'best' else 'model.pth')
                candidate = model_registry.snapshot(source, run['id'], variant)
                baseline = model_registry.snapshot(model_registry.active_path(), None, 'benchmark-baseline')
                record = benchmark_store.create('paired-search-v2', {
                    'run_id': run['id'], 'variant': variant, 'pairs': pairs, 'max_plies': max_plies, 'mode': mode, 'simulations': simulations,
                    'candidate': candidate, 'baseline': baseline})
            except (OSError, ValueError, RuntimeError, KeyError) as exc:
                return jsonify({'error': f'Cannot prepare benchmark: {exc}'}), 400
        benchmark_process.prepare(benchmark_store.root / record["id"], RESOURCE_LOCK)
        benchmark_state.update(running=True, id=record['id'])
        try:
            threading.Thread(target=run_benchmark, args=(record,), daemon=True).start()
        except Exception as exc:
            benchmark_state['running'] = False
            benchmark_store.update(record['id'], status='failed', message=str(exc), finished_at=now())
            return jsonify({'error': 'Could not start benchmark worker'}), 500
        return jsonify({'id': record['id']}), 202


@app.route('/api/admin/benchmarks/stop', methods=['POST'])
def stop_benchmark():
    stop_recovered(benchmark_store, benchmark_state["id"])
    benchmark_process.stop()
    return jsonify({'message': 'Stop requested'})


def run_benchmark(record):
    directory = benchmark_store.root / record['id']
    config = record['config']
    status, message = 'completed', 'Benchmark completed'
    try:
        if record['strategy'] == admin_suite.KIND:
            command = [sys.executable, '-u', '-m', 'evaluation.benchmarks.admin_suite', str(directory)]
        else:
            command = [sys.executable, '-u', '-m', 'evaluation.tournaments.compare_models',
                       '--candidate', str(model_registry.snapshot_path(config['candidate'])),
                       '--baseline', str(model_registry.snapshot_path(config['baseline'])),
                       '--mapping', str(model_registry.mapping), '--output', str(directory / 'report.json'),
                       '--pairs', str(config['pairs']), '--max-plies', str(config['max_plies']),
                       '--mode', config.get('mode', 'policy'), '--simulations', str(config.get('simulations', 64))]
        with (directory / 'output.log').open('w') as output:
            process = benchmark_process.launch(command, cwd=ENGINE_ROOT, stdout=output, stderr=subprocess.STDOUT)
            process.wait()
            benchmark_process.check_exit(process)
    except Exception as exc:
        status, message = 'failed', str(exc)
    finally:
        benchmark_process.finish()
        if benchmark_process.stop_requested.is_set():
            status, message = 'stopped', 'Benchmark stopped. Partial results are excluded from comparisons.'
        try:
            report = json.loads((directory / 'report.json').read_text())
            metrics = report.get('summary', {})
        except (OSError, ValueError):
            metrics = {}
        try:
            benchmark_store.update(record['id'], status=status, message=message, metrics=metrics, finished_at=now())
        finally:
            benchmark_state['running'] = False


@app.route('/api/admin/models', methods=['GET'])
def get_models():
    try:
        return jsonify(model_registry.state())
    except (OSError, ValueError):
        return jsonify({'error': 'Model registry could not be read'}), 500


@app.route('/api/admin/models/promote', methods=['POST'])
def promote_model():
    with training_start_lock:
        if training_state['is_training'] or benchmark_state['running'] or locked(RESOURCE_LOCK):
            return jsonify({'error': 'Wait for training to finish before changing the active model'}), 409
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or data.get('variant') not in ('best', 'final'):
            return jsonify({'error': 'Choose best or final model weights'}), 400
        try:
            record = run_store.read(data.get('run_id'))
            if record['strategy'] != 'csv' or record['status'] != 'completed':
                return jsonify({'error': 'Only completed CSV runs can be promoted'}), 409
            filename = 'model_best.pth' if data['variant'] == 'best' else 'model.pth'
            source = run_store.root / record['id'] / filename
            if not source.is_file():
                return jsonify({'error': 'Selected model weights do not exist'}), 409
            model_registry.verify_training_mapping(run_store.root / record['id'] / 'resume.pt')
            return jsonify(model_registry.promote(source, record['id'], data['variant']))
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            return jsonify({'error': f'Model promotion failed: {exc}'}), 400


@app.route('/api/admin/models/rollback', methods=['POST'])
def rollback_model():
    with training_start_lock:
        if training_state['is_training'] or benchmark_state['running'] or locked(RESOURCE_LOCK):
            return jsonify({'error': 'Wait for training to finish before rollback'}), 409
        try:
            return jsonify(model_registry.rollback())
        except (OSError, ValueError, RuntimeError, KeyError) as exc:
            return jsonify({'error': f'Rollback failed: {exc}'}), 400


@app.route('/api/admin/training/runs/<run_id>/resume', methods=['POST'])
def resume_training(run_id):
    with training_start_lock:
        try:
            record = run_store.read(run_id)
        except (ValueError, OSError):
            return jsonify({'error': 'Training run not found'}), 404
        if record['strategy'] != 'csv' or record['status'] not in {'stopped', 'failed', 'interrupted'}:
            return jsonify({'error': 'Only stopped or failed CSV runs can be resumed'}), 409
        if not (run_store.root / run_id / 'resume.pt').is_file():
            return jsonify({'error': 'No committed checkpoint is available for this run'}), 409
        return _start_training(record)


@app.route('/api/admin/training/runs/<run_id>/metrics', methods=['GET'])
def get_run_metrics(run_id):
    try:
        return jsonify({'series': run_store.read(run_id).get('series', [])})
    except (ValueError, OSError):
        return jsonify({'error': 'Training run not found'}), 404


@app.route('/api/admin/training/datasets', methods=['GET'])
def get_training_datasets():
    return jsonify({'datasets': datasets(ENGINE_ROOT)})


@app.route('/api/admin/training/runs', methods=['GET'])
def get_training_runs():
    return jsonify({'runs': recovered_runs(run_store, training_state.get('run_id'))})


def run_csv_training(epochs, config):
    directory = run_store.root / training_state['run_id']
    command = [sys.executable, '-u', '-m', 'training.supervised.train_csv',
               '--csv', str(ENGINE_ROOT / config['dataset']), '--epochs', str(epochs),
               '--device', config.get('device', 'auto'),
               '--batch-size', str(config['batch_size']), '--model-path', str(directory / 'model.pth'),
               '--checkpoint-path', str(directory / 'resume.pt'), '--resume' if config.get('resume') else '--no-resume',
               '--progress-every-chunks', '1', '--checkpoint-every-chunks', '1', '--json-metrics']
    if config['max_rows'] is not None:
        command += ['--max-rows', str(config['max_rows'])]
    process = training_process.launch(command, cwd=ENGINE_ROOT, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1)
    recent_output = []
    with (directory / 'output.log').open('a' if config.get('resume') else 'w') as log:
        for line in process.stdout:
            log.write(line)
            log.flush()
            recent_output = (recent_output + [line.strip()])[-5:]
            if training_process.stop_requested.is_set():
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or event.get('event') != 'training_metrics':
                continue
            training_state['metrics'].update(event)
            training_state['epochs'] = event['epoch'] if event['phase'] == 'validation' else event['epoch'] - 1
            training_state['loss_value'] = event.get('loss', training_state['loss_value'])
            training_state['accuracy'] = event.get('top1', training_state['accuracy'])
            training_state['current_status'] = f"CSV: {event['phase']} | epoch {event['epoch']}/{epochs}"
            run_store.record_metrics(training_state['run_id'], training_state['metrics'].copy(), event)
            emit_training_status()
    process.wait()
    try:
        training_process.check_exit(process)
    except RuntimeError as exc:
        detail = next((line for line in reversed(recent_output) if line), '')
        raise RuntimeError(f'{exc}: {detail[:500]}') from exc


def seed_training_candidate():
    import shutil
    destination = run_store.root / training_state['run_id'] / 'model.pth'
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = model_registry.active_path()
    if source.is_file():
        shutil.copy2(source, destination)
    return destination


def run_mirror_match_training(epochs, max_moves, white_strategy, black_strategy, fen_type):
    """Run MirrorMatch.py with specified parameters"""
    global training_state
    training_state["current_status"] = "Starting Mirror Match (model-only, from scratch)..."

    try:
        script_path = "training.mirror_match.trainer"

        candidate_path = seed_training_candidate()
        # Build command with parameters
        cmd = [
            sys.executable,
            "-m", script_path,
            "--epochs", str(epochs),
            "--model-path", str(candidate_path),
            "--games-per-epoch", "50",
            "--batch-size", "64",
            "--max-plies", str(max_moves),
            "--random-opening-plies", str(min(6, max_moves - 1)),
        ]

        run_id = training_state.get('run_id')
        config = run_store.read(run_id)['config'] if run_id else {}
        if config.get('workers'):
            cmd.extend(['--workers', str(config['workers'])])
        cmd.extend(['--worker-threads', str(config.get('worker_threads', 1))])

        print(f"Running: {' '.join(cmd)}")

        # Run the script and capture output in real-time
        process = training_process.launch(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )

        # Parse output from MirrorMatch.py in real-time
        for line in process.stdout:
            if training_process.stop_requested.is_set():
                process.terminate()
                break

            line = line.strip()
            if not line:
                continue

            print(f"🔵 MirrorMatch: {line}")

            # Try to parse as JSON first (epoch summary, model_saved, training_complete)
            try:
                data = json.loads(line)

                if "status" in data and data["status"] == "model_saved":
                    print(f"✅ Model saved at epoch {data.get('epoch', '?')}")

                elif "status" in data and data["status"] == "training_complete":
                    print(f"💾 Training completed after {data.get('total_epochs', '?')} epochs")

                elif "epoch" in data:
                    epoch = data.get("epoch", 0)
                    max_ep = data.get("max_epochs", epochs)
                    loss = data.get("loss", 0.0)
                    acc = data.get("accuracy", 0.0)
                    stats = data.get("stats", {})
                    winner = data.get("winner", "Draw")
                    samples = sum(stats.get(key, 0) for key in ("white_wins", "black_wins", "draws", "capped"))

                    training_state["epochs"] = epoch
                    training_state["max_epochs"] = max_ep
                    training_state["loss_value"] = loss
                    training_state["accuracy"] = acc
                    training_state["games_played"] = samples
                    training_state["wins_white"] = stats.get("white_wins", 0)
                    training_state["wins_black"] = stats.get("black_wins", 0)
                    training_state["draws"] = stats.get("draws", 0)

                    winner_emoji = "⚪ White" if winner == "White" else "⚫ Black" if winner == "Black" else "🤝 Draw" if winner == "Draw" else "Ply limit reached"
                    training_state["current_status"] = (
                        f"Mirror Match ({friendly_strategy(white_strategy)} vs {friendly_strategy(black_strategy)}): "
                        f"Epoch {epoch}/{max_ep} | "
                        f"Loss: {loss:.4f} | Acc: {acc:.1f}% | "
                        f"{winner_emoji} | "
                        f"⚪{stats.get('white_wins', 0)} ⚫{stats.get('black_wins', 0)} 🤝{stats.get('draws', 0)} | Capped: {stats.get('capped', 0)}"
                    )
                    emit_training_status()

                continue  # Successfully parsed as JSON, skip plain-text parsing

            except json.JSONDecodeError:
                pass

            # Plain text: parse Batch progress lines
            try:
                batch_match = re.search(r'Batch\s+(\d+)/(\d+)', line)
                if batch_match:
                    batch_num = int(batch_match.group(1))
                    total_batches = int(batch_match.group(2))

                    avg_loss_match = re.search(r'Avg Loss:\s*([0-9.]+)', line)
                    if avg_loss_match:
                        training_state["loss_value"] = float(avg_loss_match.group(1))

                    acc_match = re.search(r'Acc:\s*([0-9.]+)%', line)
                    if acc_match:
                        training_state["accuracy"] = float(acc_match.group(1))

                    training_state["current_status"] = (
                        f"Mirror Match ({friendly_strategy(white_strategy)} vs {friendly_strategy(black_strategy)}): "
                        f"Epoch {training_state['epochs']}/{training_state['max_epochs']} | "
                        f"Batch {batch_num}/{total_batches} | "
                        f"Loss: {training_state['loss_value']:.4f} | "
                        f"Acc: {training_state['accuracy']:.1f}%"
                    )
                    if batch_num % 5 == 0 or batch_num == total_batches:
                        emit_training_status()
            except Exception as e:
                print(f"Parse error: {e}")

        # Wait for process to complete
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            print("⚠️ Mirror Match process stuck, force killing...")
            process.kill()
            process.wait()

        training_process.check_exit(process)
        if training_process.stop_requested.is_set():
            return

        # Check if script saved the model
        if candidate_path.is_file():
            training_state["current_status"] = "✅ Mirror Match completed; run-local model available."
            print("💾 Model saved successfully")
        else:
            training_state["current_status"] = "✅ Mirror Match training completed"
        emit_training_status()

    except Exception as e:
        training_state["current_status"] = f"❌ Error: {str(e)}"
        print(f"❌ Mirror Match error: {str(e)}")
        raise

def run_stockfish_training(epochs):
    """Run stockfish_trainer.py with specified epochs"""
    global training_state
    training_state["current_status"] = "Starting Stockfish training..."

    try:
        script_path = "training.supervised.stockfish_trainer"

        candidate_path = seed_training_candidate()
        # Run stockfish trainer with epochs from UI
        process = training_process.launch(
            [sys.executable, "-m", script_path, "--epochs", str(epochs), "--model-path", str(candidate_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )

        epoch_count = 0

        # Parse output from stockfish_trainer.py
        for line in process.stdout:
            if training_process.stop_requested.is_set():
                process.terminate()
                break

            line = line.strip()
            if not line:
                continue

            print(f"🔵 Stockfish: {line}")

            # Parse training output
            try:
                # Parse Epoch summary line: "Epoch 1/5 - Average Loss: 0.1234"
                epoch_match = re.search(r'Epoch\s+(\d+)/(\d+)', line)
                if epoch_match:
                    epoch_count = int(epoch_match.group(1))
                    total = int(epoch_match.group(2))
                    training_state["epochs"] = epoch_count
                    training_state["max_epochs"] = total

                # Parse loss from any line (Avg Loss preferred)
                avg_loss_match = re.search(r'Avg Loss:\s*([0-9.]+)', line)
                if avg_loss_match:
                    training_state["loss_value"] = float(avg_loss_match.group(1))
                else:
                    loss_match = re.search(r'Loss:\s*([0-9.]+)', line)
                    if loss_match:
                        training_state["loss_value"] = float(loss_match.group(1))

                # Parse accuracy: "Acc: 80.0%" or "Accuracy: 80.0%"
                acc_match = re.search(r'Acc(?:uracy)?:\s*([0-9.]+)%', line)
                if acc_match:
                    training_state["accuracy"] = float(acc_match.group(1))

                # Parse batch progress
                batch_match = re.search(r'Batch\s+(\d+)/(\d+)', line)
                if batch_match:
                    batch_num = int(batch_match.group(1))
                    total_batches = int(batch_match.group(2))
                    training_state["current_status"] = (
                        f"Stockfish: Epoch {epoch_count}/{training_state['max_epochs']} | "
                        f"Batch {batch_num}/{total_batches} | "
                        f"Loss: {training_state['loss_value']:.4f} | "
                        f"Acc: {training_state['accuracy']:.1f}%"
                    )
                    # Emit every 5 batches to avoid flooding
                    if batch_num % 5 == 0 or batch_num == total_batches:
                        emit_training_status()
                elif epoch_match:
                    training_state["current_status"] = (
                        f"Stockfish: Epoch {epoch_count}/{training_state['max_epochs']} | "
                        f"Loss: {training_state['loss_value']:.4f} | "
                        f"Acc: {training_state['accuracy']:.1f}%"
                    )
                    emit_training_status()

                # Parse FEN processed count
                fen_match = re.search(r'FEN processed:\s*(\d+)', line)
                if fen_match:
                    training_state["games_played"] = int(fen_match.group(1))

            except Exception as e:
                print(f"Parse error: {e}")

        # Wait for process with timeout, force kill if stuck
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            print("⚠️ Stockfish trainer process stuck, force killing...")
            process.kill()
            process.wait()

        training_process.check_exit(process)
        if training_process.stop_requested.is_set():
            return
        if candidate_path.is_file():
            training_state["current_status"] = "✅ Stockfish training completed; run-local model saved."
        else:
            training_state["current_status"] = "✅ Stockfish training completed"
        emit_training_status()

    except Exception as e:
        training_state["current_status"] = f"Error: {str(e)}"
        print(f"❌ Stockfish error: {str(e)}")
        raise

def run_archive_alpha_training(epochs):
    """Run ArchiveAlpha.py with specified epochs"""
    global training_state
    training_state["current_status"] = "Starting Archive Alpha training..."

    try:
        # First check if ArchiveAlpha.py needs to be run with generate_pgn first
        script_path = "training.archive_alpha.trainer"

        candidate_path = seed_training_candidate()
        # Run Archive Alpha script
        process = training_process.launch(
            [sys.executable, "-m", script_path, "--epochs", str(epochs), "--training-only",
             "--model-path", str(candidate_path), "--checkpoint-path", str(candidate_path.parent / "archive_resume.pt"), "--no-resume"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )

        epoch_count = 0

        # Parse output from ArchiveAlpha.py
        for line in process.stdout:
            if training_process.stop_requested.is_set():
                process.terminate()
                break

            line = line.strip()
            if not line:
                continue

            print(f"🔵 Archive Alpha: {line}")

            try:
                # Parse Epoch header: "===== EPOCH 1/5 ====="
                epoch_match = re.search(r'EPOCH\s+(\d+)/(\d+)', line)
                if epoch_match:
                    epoch_count = int(epoch_match.group(1))
                    total = int(epoch_match.group(2))
                    training_state["epochs"] = epoch_count
                    training_state["max_epochs"] = total

                # Parse Epoch summary:
                # full-metrics: Epoch X/Y - Avg Loss: A - Accuracy: B%
                # training-only: Epoch X/Y - Avg Loss: A - Positions: ...
                epoch_summary = re.search(r'Epoch\s+(\d+)/(\d+)\s*-\s*Avg Loss:\s*([0-9.]+)(?:\s*-\s*Accuracy:\s*([0-9.]+)%)?', line)
                if epoch_summary:
                    epoch_count = int(epoch_summary.group(1))
                    training_state["epochs"] = epoch_count
                    training_state["max_epochs"] = int(epoch_summary.group(2))
                    training_state["loss_value"] = float(epoch_summary.group(3))
                    if epoch_summary.group(4) is not None:
                        training_state["accuracy"] = float(epoch_summary.group(4))
                    training_state["current_status"] = (
                        f"Archive Alpha: Epoch {epoch_count}/{training_state['max_epochs']} | "
                        f"Loss: {training_state['loss_value']:.4f} | "
                        f"Acc: {training_state['accuracy']:.1f}%"
                    )
                    emit_training_status()
                    continue

                # Parse Avg Loss from any line
                avg_loss_match = re.search(r'Avg Loss:\s*([0-9.]+)', line)
                if avg_loss_match:
                    training_state["loss_value"] = float(avg_loss_match.group(1))

                # Parse accuracy
                acc_match = re.search(r'Acc(?:uracy)?:\s*([0-9.]+)%', line)
                if acc_match:
                    training_state["accuracy"] = float(acc_match.group(1))

                # Parse Batch/chunk progress
                batch_match = re.search(r'Batch\s+(\d+)', line)
                if batch_match:
                    batch_num = int(batch_match.group(1))
                    training_state["current_status"] = (
                        f"Archive Alpha: Epoch {epoch_count}/{training_state['max_epochs']} | "
                        f"Chunk {batch_num} | "
                        f"Loss: {training_state['loss_value']:.4f} | "
                        f"Acc: {training_state['accuracy']:.1f}%"
                    )
                    if batch_num % 5 == 0:
                        emit_training_status()

                # Parse FEN processed count
                fen_match = re.search(r'FEN processed:\s*(\d+)', line)
                if fen_match:
                    training_state["games_played"] = int(fen_match.group(1))

            except Exception as e:
                print(f"Parse error: {e}")

        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            print("⚠️ Archive Alpha process stuck, force killing...")
            process.kill()
            process.wait()

        training_process.check_exit(process)
        if training_process.stop_requested.is_set():
            return
        if (layout.PRODUCTION / "danibot.pth").exists():
            training_state["current_status"] = "✅ Archive Alpha training completed! Model saved."
        else:
            training_state["current_status"] = "✅ Archive Alpha training completed"
        emit_training_status()

    except Exception as e:
        training_state["current_status"] = f"Error: {str(e)}"
        print(f"❌ Archive Alpha error: {str(e)}")
        raise

@app.route('/api/admin/elo/start', methods=['POST'])
def start_elo_estimation():
    """Reserve the engine until the evaluation worker has fully shut down."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Expected a JSON object'}), 400
    games_per_level = data.get('games_per_level', 20)
    max_level = data.get('max_level', 10)
    if type(games_per_level) is not int or not 1 <= games_per_level <= 100:
        return jsonify({'error': 'games_per_level must be an integer from 1 to 100'}), 400
    if type(max_level) is not int or not 0 <= max_level <= 20:
        return jsonify({'error': 'max_level must be an integer from 0 to 20'}), 400

    with training_start_lock:
        if elo_state['is_running'] or training_state['is_training'] or benchmark_state['running']:
            return jsonify({'error': 'Training, benchmark or ELO estimation already in progress'}), 409
        try:
            resource = lock_file(RESOURCE_LOCK)
        except RuntimeError:
            return jsonify({'error': 'Another managed job is using the engine'}), 409
        elo_stop_requested.clear()
        elo_state.update(is_running=True, games_per_level=games_per_level,
                         max_level=max_level, current_level=0, current_game=0,
                         results={}, estimated_elo=None, status='Starting ELO estimation...')
        try:
            thread = threading.Thread(target=run_elo_estimation,
                                      args=(games_per_level, max_level, resource), daemon=True)
            thread.start()
        except Exception:
            elo_state.update(is_running=False, status='Could not start ELO worker')
            resource.close()
            return jsonify({'error': 'Could not start ELO worker'}), 500
        emit_elo_status()
    return jsonify({'message': f'ELO estimation started: {games_per_level} games/level, levels 0-{max_level}'})


@app.route('/api/admin/elo/stop', methods=['POST'])
def stop_elo_estimation():
    with training_start_lock:
        if elo_state['is_running']:
            elo_stop_requested.set()
            elo_state['status'] = 'Stopping ELO estimation...'
            emit_elo_status()
    return jsonify({'message': 'ELO stop requested'})

@app.route('/api/admin/elo/status', methods=['GET'])
def get_elo_status():
    """Get current ELO estimation status"""
    return jsonify(elo_state)

def run_elo_estimation(games_per_level, max_level, resource):
    """Run ELO estimation in background thread"""
    global elo_state
    import chess.engine as ce

    SKILL_TO_ELO = {
        0: 800, 1: 900, 2: 1000, 3: 1050, 4: 1100,
        5: 1200, 6: 1300, 7: 1400, 8: 1500, 9: 1600,
        10: 1700, 11: 1800, 12: 1900, 13: 2000, 14: 2100,
        15: 2200, 16: 2400, 17: 2600, 18: 2800, 19: 3000, 20: 3200,
    }

    engine = None
    danibot = None
    try:
        if elo_stop_requested.is_set():
            return
        engine_path = os.getenv('STOCKFISH_PATH') or shutil.which('stockfish')
        if not engine_path:
            engine_path = next((path for path in ('/opt/homebrew/bin/stockfish', '/usr/local/bin/stockfish', '/usr/games/stockfish')
                                if os.path.isfile(path) and os.access(path, os.X_OK)), None)
        if not engine_path:
            raise RuntimeError('Stockfish not found. Set STOCKFISH_PATH or install it on PATH.')
        danibot = ChessAI(shared_inference=True, is_white=True, default_strategy='model')
        danibot.epsilon = 0.0

        engine = ce.SimpleEngine.popen_uci(engine_path)

        for level in range(0, max_level + 1):
            if elo_stop_requested.is_set():
                return

            elo_state["current_level"] = level
            elo_approx = SKILL_TO_ELO.get(level, "?")
            elo_state["status"] = f"Testing vs Stockfish Level {level} (ELO ~{elo_approx})..."
            emit_elo_status()

            engine.configure({"Skill Level": level})

            wins, draws, losses, capped = 0, 0, 0, 0

            for g in range(games_per_level):
                if elo_stop_requested.is_set():
                    return

                elo_state["current_game"] = g + 1
                elo_state["status"] = (
                    f"Level {level} (ELO ~{elo_approx}) | "
                    f"Game {g+1}/{games_per_level} | "
                    f"Score: {wins}W/{draws}D/{losses}L | Unfinished: {capped}"
                )
                if (g + 1) % 2 == 0:
                    emit_elo_status()

                board = chess.Board()
                danibot_is_white = (g % 2 == 0)
                move_count = 0

                while not board.is_game_over() and move_count < ELO_MAX_PLIES:
                    if elo_stop_requested.is_set():
                        return
                    move_count += 1
                    if (board.turn == chess.WHITE) == danibot_is_white:
                        move = danibot.get_best_move_from_model(board)
                    else:
                        result = engine.play(board, ce.Limit(time=0.01))
                        move = result.move

                    if elo_stop_requested.is_set():
                        return
                    if move is None or move not in board.legal_moves:
                        raise RuntimeError('Evaluation engine returned no legal move')
                    board.push(move)

                if elo_stop_requested.is_set():
                    return
                result = board.result()
                if result == "1-0":
                    if danibot_is_white:
                        wins += 1
                    else:
                        losses += 1
                elif result == "0-1":
                    if danibot_is_white:
                        losses += 1
                    else:
                        wins += 1
                elif result == "1/2-1/2":
                    draws += 1
                else:
                    capped += 1

                total = wins + draws + losses
                wr = (wins + 0.5 * draws) / total if total else None
                elo_state["results"][str(level)] = {
                    "wins": wins, "draws": draws, "losses": losses,
                    "capped": capped, "scored_games": total,
                    "win_rate": round(wr, 3) if wr is not None else None,
                    "elo": SKILL_TO_ELO.get(level, 0)
                }
                emit_elo_status()

            # Stop only on a strict collapse score at one level: 0W / 0D / 10L.
            if wins == 0 and draws == 0 and losses >= 10:
                elo_state["status"] = f"Stopped at level {level} — reached 0W/0D/10L"
                break

        if elo_stop_requested.is_set():
            return

        # Calculate estimated ELO
        best_level = None
        best_diff = float('inf')
        for lvl_str, data in elo_state["results"].items():
            if data['win_rate'] is None:
                continue
            diff = abs(data["win_rate"] - 0.5)
            if diff < best_diff:
                best_diff = diff
                best_level = int(lvl_str)

        if best_level is None:
            elo_state.update(estimated_elo=None, status='No completed games; ELO estimate unavailable')
            return
        base_elo = SKILL_TO_ELO.get(best_level, 800)
        wr_at_best = elo_state["results"].get(str(best_level), {}).get("win_rate", 0.5)

        if wr_at_best > 0.5 and best_level + 1 in SKILL_TO_ELO:
            next_elo = SKILL_TO_ELO[best_level + 1]
            estimated = base_elo + (next_elo - base_elo) * (wr_at_best - 0.5) * 2
        elif wr_at_best < 0.5 and best_level - 1 in SKILL_TO_ELO:
            prev_elo = SKILL_TO_ELO[best_level - 1]
            estimated = base_elo - (base_elo - prev_elo) * (0.5 - wr_at_best) * 2
        else:
            estimated = base_elo

        elo_state["estimated_elo"] = round(estimated)
        elo_state["status"] = f"Heuristic ELO estimate: {elo_state['estimated_elo']} (completed games only)"

    except Exception as e:
        elo_state["status"] = f"❌ Error: {str(e)}"
        print(f"❌ ELO estimation error: {e}")
    finally:
        # Always close both UCI engines, including initialization/play failures.
        for instance in (engine, getattr(danibot, 'engine', None)):
            if instance is not None:
                try:
                    instance.quit()
                except Exception:
                    try: instance.close()
                    except Exception: pass
        with training_start_lock:
            if elo_stop_requested.is_set():
                elo_state.update(status='Stopped by user', estimated_elo=None)
            elo_state['is_running'] = False
            resource.close()
        emit_elo_status()


@socketio.on('connect')
def handle_connect(auth=None):
    """Send current training status when a client connects"""
    if not admin_authorized():
        return False
    if session.get('admin_id'):
        join_room('admin:' + session['admin_id'])
        sid = request.sid
        remaining = max(0, 8 * 3600 - (time.time() - session['admin_issued']))
        def expire():
            socketio.sleep(remaining)
            socketio.server.disconnect(sid, namespace='/')
        socketio.start_background_task(expire)
    emit('training_status', get_training_status().get_json())
    emit('elo_status', elo_state)

if __name__ == '__main__':
    from serve import main
    main()
