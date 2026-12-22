from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest.mock import Mock, patch

import chess
import numpy as np
import pytest

from integrations.lichess.lichess_bot import Runner, isolated_bot
from integrations.lichess.resources import allocate
from search.shared_inference import SharedInference


def rapid_runner():
    api = Mock()
    api.request.side_effect = lambda path, **kwargs: {
        '/api/account/playing': {'nowPlaying': [{'gameId': 'one'}]},
        '/api/challenge': {'out': []},
        '/api/account': {'perfs': {'rapid': {'rating': 2110}}},
    }.get(path, {'challenge': {'id': 'two'}})
    api.stream.return_value = iter([
        {'id': 'blitzer', 'perfs': {'blitz': {'rating': 2300}}},
        {'id': 'rapidbot', 'perfs': {'rapid': {'rating': 2250}}}])
    runner = Runner(api, Mock(), 'miguel', auto_challenge=True, clock='10+0', max_games=2)
    runner.connected = True
    runner.active.add('one')
    return runner


@patch('integrations.lichess.lichess_bot.ready_for_game', return_value=True)
def test_rapid_outgoing_and_capacity(_):
    runner = rapid_runner()
    runner.auto_step()
    runner.api.request.assert_called_with('/api/challenge/rapidbot', post=True, data={
        'rated': 'true', 'clock.limit': 600, 'clock.increment': 0,
        'color': 'random', 'variant': 'standard'})
    assert runner.pending == 'two'
    with patch('integrations.lichess.lichess_bot.threading.Thread'):
        runner.event(dict(type='gameStart', game={'id': 'two'}))
    assert runner.pending is None
    runner.next_challenge = 0
    runner.api.request.reset_mock()
    runner.auto_step()
    runner.api.request.assert_not_called()


@patch('integrations.lichess.lichess_bot.ready_for_game', return_value=True)
def test_incoming_reserves_last_slot(_):
    runner = rapid_runner()
    for gid, action in [('two', 'accept'), ('three', 'decline')]:
        runner.event(dict(type='challenge', challenge=dict(
            id=gid, challenger={'id': 'guest', 'rating': 900}, variant={'key': 'standard'},
            speed='bullet', rated=False)))
        runner.api.request.assert_called_with(f'/api/challenge/{gid}/{action}', post=True)


def test_tactical_and_clock_priorities():
    board = chess.Board()
    def plan(speed='rapid', clock=500000, busy=2):
        return allocate(board, speed, clock, 20000, 4, 2, busy)
    assert plan(busy=1).simulations == 20000
    normal = plan()
    assert normal.tree_workers == 2 and normal.simulations == 10000
    for move in ('e4', 'd5', 'Bb5+'):
        board.push_san(move)
    assert plan('correspondence').priority < normal.priority < plan().priority < plan(clock=2000).priority
    assert normal.simulations < plan().simulations <= 20000


def test_games_share_raw_predictions_only(monkeypatch):
    from core.chess_ai import ChessAI
    monkeypatch.setenv('CHESS_INFERENCE_DEVICE', 'cpu')
    bot = ChessAI(default_strategy='mcts', shared_inference=True)
    barrier = Barrier(2)
    with SharedInference(bot.model, bot.device) as queue:
        def search(priority):
            b = chess.Board()
            m = isolated_bot(bot).mcts
            m.shared_queue = queue.lane(priority)
            m.retain_root = True
            barrier.wait(timeout=10)
            move = m.search(b, 64, mate_depth=1)
            assert move in b.legal_moves
            return m
        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(search, [0, 4])
        assert a._cache is not b._cache and a._root is not b._root
        assert queue.reused > 0 and not bot.mcts._cache


def test_priority_queue_skips_background_backlog():
    seen = []
    waiting, release = Event(), Event()
    def model(x):
        seen.append(int(x.item()))
        if len(seen) == 1:
            waiting.set()
            assert release.wait(5)
        return x
    with SharedInference(model, 'cpu', capacity=1) as queue, ThreadPoolExecutor(3) as pool:
        def submit(key, priority):
            return pool.submit(queue.lane(priority).predict, [key], np.array([key], dtype=np.float32))
        first = submit(1, 0)
        assert waiting.wait(5)
        with patch('search.shared_inference.monotonic', return_value=100):
            slow = submit(2, 0)
            fast = submit(3, 4)
            with queue.queue.not_empty:
                assert queue.queue.not_empty.wait_for(lambda: len(queue.queue.queue) == 2, timeout=3)
            release.set()
            for future in (first, slow, fast):
                future.result(timeout=5)
        assert seen == [1, 3, 2]


@pytest.mark.parametrize('increment', [0, 20])
@patch('integrations.lichess.lichess_bot.ready_for_game', return_value=True)
def test_classical_outgoing_uses_classical_rating(_, increment):
    runner = rapid_runner()
    runner.clock = f'30+{increment}'
    runner.api.stream.return_value = iter([
        {'id': 'rapidbot', 'perfs': {'rapid': {'rating': 2400}}},
        {'id': 'classicalbot', 'perfs': {'classical': {'rating': 2200}}}])
    runner.auto_step()
    runner.api.request.assert_called_with('/api/challenge/classicalbot', post=True, data={
        'rated': 'true', 'clock.limit': 1800, 'clock.increment': increment,
        'color': 'random', 'variant': 'standard'})
