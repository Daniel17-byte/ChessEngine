"""Parity of native and portable timed search decisions."""
import random
import time

import chess
import pytest

from core.chess_ai import adaptive_widths
from evaluation.benchmarks.rust_policy import positions
from integrations.lichess import lichess_bot as bot
from search import clock, mate_search, mcts_defense, opponent, tactical_kernels

rust = pytest.importorskip('fastgame.mcts_rust')
pytestmark = pytest.mark.skipif(not hasattr(rust, 'clock_limits'), reason='Rebuild Rust clock')


def test_clocks_and_depth(monkeypatch):
    rng = random.Random(37)
    boards = [None, chess.Board(), chess.Board('7k/8/8/4K3/8/8/Q7/8 w - - 0 1')]
    boundaries = [None, 0, 499, 500, 1000, 2250, 15000, 30000, 30500, 60000, 90000, 180000]
    for i in range(5000):
        own = rng.choice(boundaries) if i % 2 else rng.randrange(200000)
        rival = rng.choice(boundaries) if i % 3 else rng.randrange(200000)
        inc = rng.choice([0, 2000, 2000, 5000, 60000])
        state = dict(wtime=own, btime=rival, winc=inc, binc=inc)
        if i % 7 == 0:
            del state['binc']
        color = bool(i % 2)
        board = rng.choice(boards)
        depth = rng.choice([1, 3, 5, 6, 11, 12])
        strategy = rng.choice(['model', 'hybrid', 'mcts'])
        previous = i % 5
        results = []
        for backend in (None, rust):
            monkeypatch.setattr(clock, 'backend', backend)
            plan = bot.search_plan(state, color, depth, 12000, previous_extra=previous)
            limits = bot.clock_limits(state, color, depth, 12000, strategy, previous, board=board)
            opening = bot.opening_budget(state, color, limits[1]) if None not in (own, rival) else None
            results.append((plan, limits, opening))
        assert results[0] == results[1], (state, color, depth, strategy, previous)
        if limits[1] is not None:
            assert 0 <= limits[1] <= max(0, state['wtime' if color else 'btime'] - 500) / 1000


def test_local_clock_policies(monkeypatch):
    for i, b in enumerate(positions(150)):
        seconds = (.079, .08, .18, .45, .5, 1, 1.5, 3, 8, 24)[i % 10]
        profile = dict(rating=2499 + i % 2, style=['tactical', 'unpredictable', 'quiet'][i % 3])
        b.fullmove_number = 16 + i % 25
        state = dict(wtime=180000, btime=130000, winc=2000, binc=2000)
        if not b.turn:
            state['wtime'], state['btime'] = state['btime'], state['wtime']
        results = []
        for backend in (None, rust):
            monkeypatch.setattr(clock, 'backend', backend)
            results.append((bot.middlegame_push(b, state, set(), 8),
                            mate_search.mate_plan(b, 5, seconds),
                            adaptive_widths(seconds, 5),
                            opponent.reply_width(profile, i % 5, i % 7 == 0, seconds),
                            clock.mcts_limits(b, 100., seconds, True, False, bool(i % 3))))
        assert results[0] == results[1], b.fen()


def test_defense_parity(monkeypatch):
    monkeypatch.setattr(tactical_kernels, 'backend', rust)
    for b in positions(100):
        before = b.fen()
        moves = list(b.legal_moves)[:8]
        expected = mcts_defense._portable_pawn_options(b, moves, time.monotonic()+2)
        assert mcts_defense.pawn_options(b, moves, time.monotonic()+2) == expected, before
        for move in b.generate_legal_captures():
            expected = mcts_defense._portable_counterplay(b, move, time.monotonic()+1)
            assert mcts_defense.counterplay(b, move, time.monotonic()+1) == expected, (before, move)
        assert b.fen() == before and not b.move_stack
