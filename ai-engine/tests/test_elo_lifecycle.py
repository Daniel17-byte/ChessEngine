import threading
from types import SimpleNamespace

import chess.engine
import pytest
import api.app as api
from runtime.job_supervisor import lock_file, locked


@pytest.fixture
def context(monkeypatch, tmp_path):
    monkeypatch.setattr(api, 'RESOURCE_LOCK', tmp_path / 'engine.lock')
    monkeypatch.setattr(api, 'elo_stop_requested', threading.Event())
    monkeypatch.setattr(api, 'elo_state', {**api.elo_state, 'is_running': False, 'results': {}, 'estimated_elo': None})
    monkeypatch.setattr(api, 'training_state', {**api.training_state, 'is_training': False})
    monkeypatch.setattr(api, 'benchmark_state', {'running': False, 'id': None})
    monkeypatch.setattr(api, 'emit_elo_status', lambda: None)
    monkeypatch.setitem(api.app.config, 'ADMIN_ACCESS_TOKEN', 't' * 48)
    client = api.app.test_client()
    assert client.post('/api/admin/session', json={'token': 't' * 48}).status_code == 200
    return client


@pytest.mark.parametrize('payload', [[], {'games_per_level': True}, {'games_per_level': 0},
                                    {'games_per_level': 101}, {'games_per_level': '20'},
                                    {'max_level': -1}, {'max_level': 21}, {'max_level': 1.5}])
def test_invalid_elo_settings_never_reserve_engine(context, payload):
    assert context.post('/api/admin/elo/start', json=payload).status_code == 400
    assert not locked(api.RESOURCE_LOCK)
    assert not api.elo_state['is_running']


def test_elo_rejects_resource_owned_by_another_worker(context):
    resource = lock_file(api.RESOURCE_LOCK)
    try:
        assert context.post('/api/admin/elo/start', json={}).status_code == 409
    finally:
        resource.close()


def test_stop_retains_reservation_until_worker_exits(context, monkeypatch):
    pending = []
    class DeferredThread:
        def __init__(self, target, args, **kwargs): pending.append((target, args))
        def start(self): pass
    monkeypatch.setattr(api.threading, 'Thread', DeferredThread)
    assert context.post('/api/admin/elo/start', json={'max_level': 0}).status_code == 200
    assert locked(api.RESOURCE_LOCK)
    try:
        assert context.post('/api/admin/training/start', json={'strategy': 'csv'}).status_code == 409
        assert context.post('/api/admin/elo/stop').status_code == 200
        assert api.elo_state['is_running']
        assert context.post('/api/admin/elo/start', json={}).status_code == 409
    finally:
        api.elo_stop_requested.set()
        target, args = pending[0]
        target(*args)
    assert not locked(api.RESOURCE_LOCK)
    assert not api.elo_state['is_running']
    assert api.elo_state['status'] == 'Stopped by user'
    assert api.elo_state['estimated_elo'] is None


def test_thread_start_failure_releases_reservation(context, monkeypatch):
    class BrokenThread:
        def __init__(self, **kwargs): pass
        def start(self): raise RuntimeError('cannot start')
    monkeypatch.setattr(api.threading, 'Thread', BrokenThread)
    assert context.post('/api/admin/elo/start', json={}).status_code == 500
    assert not locked(api.RESOURCE_LOCK)
    assert not api.elo_state['is_running']


@pytest.mark.parametrize('mode', ['cancel_move', 'play_failure', 'startup_failure'])
def test_worker_cleans_up_engines_without_scoring_interrupted_game(context, monkeypatch, mode):
    closed = []
    class Engine:
        def configure(self, options): pass
        def play(self, board, limit): raise RuntimeError('play failed')
        def quit(self):
            # Reservation remains held throughout cleanup.
            assert locked(api.RESOURCE_LOCK)
            closed.append('opponent')
    class Bot:
        engine = SimpleNamespace(quit=lambda: closed.append('bot'))
        def get_best_move_from_model(self, board):
            if mode == 'cancel_move': api.elo_stop_requested.set()
            return next(iter(board.legal_moves))
    def start_engine(path):
        assert path == '/test/stockfish'
        if mode == 'startup_failure': raise RuntimeError('startup failed')
        return Engine()
    monkeypatch.setenv('STOCKFISH_PATH', '/test/stockfish')
    monkeypatch.setattr(api, 'ChessAI', lambda **kwargs: Bot())
    monkeypatch.setattr(chess.engine.SimpleEngine, 'popen_uci', start_engine)
    api.elo_state['is_running'] = True
    api.run_elo_estimation(2, 0, lock_file(api.RESOURCE_LOCK))
    assert closed == (['bot'] if mode == 'startup_failure' else ['opponent', 'bot'])
    assert not api.elo_state['is_running'] and not locked(api.RESOURCE_LOCK)
    assert api.elo_state['results'] == {}
    assert api.elo_state['estimated_elo'] is None
    assert ('Stopped by user' if mode == 'cancel_move' else 'Error:') in api.elo_state['status']


@pytest.mark.parametrize('scenario', ['all_capped', 'draws', 'both_colors', 'mixed', 'invalid_move', 'configure_failure'])
def test_scoring_requires_finished_games(context, monkeypatch, scenario):
    # Use real python-chess results: checkmate, insufficient material, and a
    # starting position that remains ongoing after a short evaluation budget.
    real_board = api.chess.Board
    mate = '7k/6Q1/5K2/8/8/8/8/8 b - - 0 1'
    draw = '7k/8/5K2/8/8/8/8/8 w - - 0 1'
    positions = {
        'draws': [draw, draw], 'both_colors': [mate, mate],
        'mixed': [mate, api.chess.STARTING_FEN],
    }.get(scenario, [api.chess.STARTING_FEN] * 8)
    boards = iter(positions)
    monkeypatch.setattr(api.chess, 'Board', lambda: real_board(next(boards)))
    monkeypatch.setattr(api, 'ELO_MAX_PLIES', 2)
    monkeypatch.setenv('STOCKFISH_PATH', '/test/stockfish')
    class Engine:
        def configure(self, options):
            if scenario == 'configure_failure': raise RuntimeError('unsupported skill')
        def play(self, board, limit): return SimpleNamespace(move=next(iter(board.legal_moves)))
        def quit(self): pass
    class Bot:
        engine = None
        def get_best_move_from_model(self, board):
            return None if scenario == 'invalid_move' else next(iter(board.legal_moves))
    monkeypatch.setattr(api, 'ChessAI', lambda **kwargs: Bot())
    monkeypatch.setattr(chess.engine.SimpleEngine, 'popen_uci', lambda path: Engine())
    api.elo_state['is_running'] = True
    api.run_elo_estimation(2, 3 if scenario == 'all_capped' else 0, lock_file(api.RESOURCE_LOCK))
    assert not locked(api.RESOURCE_LOCK)
    if scenario in ('invalid_move', 'configure_failure'):
        assert 'Error:' in api.elo_state['status']
        assert api.elo_state['results'] == {}
        assert api.elo_state['estimated_elo'] is None
        return
    result = api.elo_state['results']['0']
    if scenario == 'all_capped':
        assert len(api.elo_state['results']) == 4  # No early stop from unscored games.
        assert result['capped'] == 2 and result['draws'] == 0
        assert result['scored_games'] == 0 and result['win_rate'] is None
        assert api.elo_state['estimated_elo'] is None
        assert 'No completed games' in api.elo_state['status']
    elif scenario == 'draws':
        assert result['draws'] == 2 and result['capped'] == 0
        assert result['scored_games'] == 2 and result['win_rate'] == .5
    elif scenario == 'both_colors':
        assert result['wins'] == 1 and result['losses'] == 1
        assert result['scored_games'] == 2 and result['win_rate'] == .5
    else:
        assert result['wins'] == 1 and result['capped'] == 1 and result['draws'] == 0
        assert result['scored_games'] == 1 and result['win_rate'] == 1
