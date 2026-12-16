"""Guest-accessible puzzles and read-only live broadcasts."""
from config import paths as layout
from search.opening_book import settings as book_settings, OPTIONS as OPENINGS
import csv
import os
import random
import secrets
import threading
import time
from pathlib import Path
import chess
import chess.engine
from search.repetition import played_result
from flask import request, jsonify
from api.progress import identity, puzzle_result
from integrations.stockfish.stockfish_path import stockfish_path
from integrations.stockfish.stockfish_strength import configure_elo, installed_elo_options
from models.production_models import DEFAULT_MODEL, MODELS, model_path, available_models


def puzzle_row(path, low, high, rng=random):
    with Path(path).open('rb') as stream:
        fields=stream.readline().decode('utf-8-sig').strip().split(',')
        start=stream.tell(); size=os.fstat(stream.fileno()).st_size
        if size <= start: raise ValueError('Puzzle CSV is empty')
        for _ in range(500):
            stream.seek(rng.randrange(start,size))
            stream.readline(); line=stream.readline()
            if not line: stream.seek(start);line=stream.readline()
            try:
                row=dict(zip(fields,next(csv.reader([line.decode('utf-8')]))))
                if low <= int(row['Rating']) <= high:
                    board=chess.Board(row['FEN']); moves=row['Moves'].split()
                    if not board.is_valid() or len(moves)<2:continue
                    for uci in moves: board.push_uci(uci)
                    return row
            except (ValueError, KeyError, UnicodeError, csv.Error):continue
    raise ValueError('No puzzle found in this rating range; try a wider range')


def configure_strength(engine, rating):
    return configure_elo(engine, rating, threads=1)


def participant_config(value):
    if not isinstance(value, dict):
        raise ValueError('Each participant must be an object')
    identifier = value.get('modelId', DEFAULT_MODEL)
    if identifier == 'stockfish':
        rating = value.get('rating', 2000)
        bounds = installed_elo_options()
        if type(rating) is not int or not bounds['min'] <= rating <= bounds['max']:
            raise ValueError(f"Stockfish UCI Elo must be between {bounds['min']} and {bounds['max']}")
        return dict(modelId='stockfish', strategy='stockfish', rating=rating)
    model_path(identifier)
    strategy = value.get('strategy', 'model')
    from core.chess_ai import PLAY_STRATEGIES
    if strategy not in PLAY_STRATEGIES:
        raise ValueError('Unknown model strategy')
    opening, count = book_settings(value)
    return dict(modelId=identifier, strategy=strategy, opening=opening, bookMoves=count)


def participant_label(config):
    if config['modelId'] == 'stockfish':
        return f"Stockfish {config['rating']} (UCI Elo)"
    return f"{MODELS[config['modelId']][0]} · {config['strategy'].replace('_',' ').upper()}"


def board_view(board):
    replay=board.root();moves=[]
    for move in board.move_stack:
        moves.append({'san':replay.san(move),'uci':move.uci(),'color':'white' if replay.turn else 'black'})
        replay.push(move)
    result = played_result(board)
    return {'board':board.fen(),'moves':moves,'result':result, 'finished':result != '*'}


def register_study_routes(app, current_sessions, session_lock, notify=lambda _: None):
    puzzles={}; broadcasts={}; lock=threading.RLock()

    def clean():
        now=time.time()
        for key in list(puzzles):
            if now-puzzles[key]['time']>3600: puzzles.pop(key)
        for key in list(broadcasts):
            if broadcasts[key]['status']!='playing' and now-broadcasts[key]['created']>3600: broadcasts.pop(key)

    def puzzle_view(state):
        return dict(token=state['token'],puzzleId=state['row']['PuzzleId'],board=state['board'].fen(),
                    rating=int(state['row']['Rating']),themes=state['row'].get('Themes','').split(),
                    color=state['color'],solved=state['index']>=len(state['line']),
                    last_move=state['board'].peek().uci() if state['board'].move_stack else None,
                    source=state['row'].get('GameUrl',''))

    @app.get('/api/game/puzzles/next')
    def next_puzzle():
        try:
            low=int(request.args.get('minRating',800));high=int(request.args.get('maxRating',2000))
            if not 0<=low<=high<=4000:raise ValueError('Invalid rating interval')
            if request.args.get('daily') == '1':
                low, high = 1000, 1800
                rng = random.Random(int(time.time() // 86400))
                row = puzzle_row(app.config.get('PUZZLE_CSV', layout.PUZZLE_CSV), low, high, rng)
            else:
                row=puzzle_row(app.config.get('PUZZLE_CSV',layout.PUZZLE_CSV),low,high)
        except (OSError,ValueError) as exc:return jsonify(error=str(exc)),400
        board=chess.Board(row['FEN']);line=row['Moves'].split();board.push_uci(line[0]);token=secrets.token_urlsafe(24)
        state=dict(actor=identity(),row=row,line=line,index=1,board=board,color='white' if board.turn else 'black',token=token,time=time.time())
        with lock:
            clean()
            if len(puzzles)>=2000:puzzles.pop(next(iter(puzzles)))
            puzzles[token]=state
        return jsonify(puzzle_view(state))

    @app.post('/api/game/puzzles/move')
    def puzzle_move():
        data=request.get_json(silent=True) or {}
        if not isinstance(data,dict):return jsonify(error='Expected object'),400
        with lock:
            clean(); state=puzzles.get(str(data.get('token','')))
            if state is None:return jsonify(error='Puzzle expired. Load another puzzle.'),404
            if state.get('actor') and state['actor'] != identity():
                return jsonify(error="Puzzle belongs to another account"),403
            if state['index']>=len(state['line']):return jsonify(**puzzle_view(state),correct=True)
            if data.get('move')!=state['line'][state['index']]:
                puzzle_result(state, 0)
                return jsonify(**puzzle_view(state),correct=False)
            state['board'].push_uci(data['move']);state['index']+=1
            if state['index']<len(state['line']):
                state['board'].push_uci(state['line'][state['index']]);state['index']+=1
            if state["index"] >= len(state["line"]):
                puzzle_result(state, 1)
            return jsonify(**puzzle_view(state),correct=True)

    @app.post('/api/game/puzzles/hint')
    def puzzle_hint():
        data=request.get_json(silent=True) or {}
        if not isinstance(data,dict):return jsonify(error='Expected object'),400
        with lock:
            clean()
            state=puzzles.get(str(data.get('token','')))
            if state is None or state['index']>=len(state['line']):return jsonify(error='No active puzzle'),404
            if state.get('actor') and state['actor'] != identity():
                return jsonify(error="Puzzle belongs to another account"),403
            puzzle_result(state, 0)
            return jsonify(square=state['line'][state['index']][:2])

    def play_broadcast(identifier):
        engines=[]
        try:
            from core.chess_ai import ChessAI
            with lock: state=broadcasts[identifier]
            players = {}
            for color, side in ((chess.WHITE, 'white'), (chess.BLACK, 'black')):
                config = state['participants'][side]
                if config['modelId'] == 'stockfish':
                    engine = chess.engine.SimpleEngine.popen_uci(stockfish_path(), timeout=5)
                    engines.append(engine)
                    label = configure_strength(engine, config['rating'])
                    players[color] = engine
                    with lock: state[side] = label
                else:
                    players[color] = ChessAI(shared_inference=True, is_white=color, default_strategy=config['strategy'], model_id=config['modelId'])
                    players[color].opening_config = book_settings(config)
            for _ in range(240):
                with lock:
                    if state['stop'] or time.time()-state['created']>900:break
                    board=state['board'].copy()
                if played_result(board) != '*':break
                player = players[board.turn]
                config = state['participants']['white' if board.turn else 'black']
                move = (player.play(board, chess.engine.Limit(time=.1)).move
                        if config['modelId'] == 'stockfish' else player.select_move(board, config['strategy']))
                if move is None or move not in board.legal_moves:raise ValueError('Engine returned no legal move')
                with lock:
                    if state['stop']: break
                    state['board'].push(move)
                notify(identifier)
                time.sleep(.35)
            with lock:state['status']='finished' if played_result(state['board']) != '*' else 'stopped'
        except Exception as exc:
            with lock:broadcasts[identifier].update(status='error',error=str(exc))
        finally:
            notify(identifier)
            for engine in engines:
                try:engine.quit()
                except Exception:pass

    @app.get('/api/game/live/options')
    def live_options():
        try:
            stockfish = installed_elo_options()
        except Exception:
            stockfish = None
        return jsonify(openings=OPENINGS, models=available_models(), defaultModel=DEFAULT_MODEL, strategies=['model','pure_model','tactical','mcts','hybrid'], stockfish=stockfish)

    @app.post('/api/game/live/create')
    def create_broadcast():
        data=request.get_json(silent=True) or {}
        if not isinstance(data,dict):return jsonify(error='Expected object'),400
        try:
            participants = {
                'white': participant_config(data.get('white', {'modelId': DEFAULT_MODEL})),
                'black': participant_config(data.get('black', {'modelId': 'stockfish', 'rating': data.get('rating', 2000)})),
            }
        except (ValueError, TypeError) as exc:
            return jsonify(error=str(exc)), 400
        except Exception:
            return jsonify(error='Cannot read Stockfish Elo options'), 503
        if any(c['modelId']=='stockfish' for c in participants.values()) and not stockfish_path():
            return jsonify(error='Stockfish is unavailable'),503
        with lock:
            clean()
            if sum(s['status']=='playing' for s in broadcasts.values())>=2:return jsonify(error='Two AI broadcasts are already running. Watch an existing game.'),409
            if len(broadcasts)>=32:
                oldest=next((k for k,s in broadcasts.items() if s['status']!='playing'),None)
                if oldest:broadcasts.pop(oldest)
            identifier='ai-'+secrets.token_hex(8);token=secrets.token_urlsafe(24)
            broadcasts[identifier]=dict(board=chess.Board(),status='playing',white=participant_label(participants['white']),black=participant_label(participants['black']),participants=participants,created=time.time(),stop=False,token=token)
            threading.Thread(target=play_broadcast,args=(identifier,),daemon=True).start()
        return jsonify(id=identifier,stopToken=token)

    @app.post('/api/game/live/<identifier>/stop')
    def stop_broadcast(identifier):
        data=request.get_json(silent=True) or {}
        if not isinstance(data,dict):return jsonify(error='Expected object'),400
        with lock:
            state=broadcasts.get(identifier)
            if state is None:return jsonify(error='Match not found'),404
            if not secrets.compare_digest(str(data.get('stopToken','')),state['token']):return jsonify(error='Only the creator can stop this broadcast'),403
            state['stop']=True
        return jsonify(stopped=True)

    @app.get('/api/game/live')
    def list_live():
        with lock:
            clean()
            result=[dict(id=k,kind='ai',white=s['white'],black=s['black'],status=s['status'],plies=len(s['board'].move_stack)) for k,s in broadcasts.items()]
        with session_lock: sessions=list(current_sessions().items())
        for key,state in sessions:
            if state['game_type']=='pvp' and len(state['player_colors'])==2:
                with state['move_lock']:
                    board=state['game'].board
                    if played_result(board) == '*':result.append(dict(id=key,kind='pvp',white='Jucător cu albele',black='Jucător cu negrele',status='playing',plies=len(board.move_stack)))
        return jsonify(matches=result)

    @app.get('/api/game/live/<identifier>')
    def watch_live(identifier):
        with lock:
            state=broadcasts.get(identifier)
            if state is not None:return jsonify(**board_view(state['board']),id=identifier,white=state['white'],black=state['black'],status=state['status'],participants=state['participants'],error=state.get('error'))
        with session_lock:state=current_sessions().get(identifier)
        if state is None or state['game_type']!='pvp':return jsonify(error='Live match not found'),404
        with state['move_lock']:
            return jsonify(**board_view(state['game'].board),id=identifier,white='Jucător cu albele',black='Jucător cu negrele',status='playing')
