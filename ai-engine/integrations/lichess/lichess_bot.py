"""Lichess BOT bridge: Clock-aware MCTS or neural minimax."""
from pathlib import Path

# Direct script launches only put integrations/lichess on the import path.
if __name__ == "__main__" and not __package__:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from config import paths as layout
import argparse
import copy
import math
import json
import logging
import threading
import subprocess
import sys
import re
import time
from integrations.lichess.style import observe, weights
from integrations.lichess.matchmaking import History
from integrations.lichess.positions import initial_board
from integrations.lichess.resources import allocate
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import chess
from search import clock as timing
from search.mate_search import DEFAULT_DEPTH
from search.mcts_defense import pressure
from search.mobility import trap_threats
from search.endgames import root_solution
from search.repetition import prevent_stalemate
from search.opening_book import OPTIONS, book_move, validate_book
from models.production_models import MODELS, DEFAULT_MODEL

HYBRID_CAP = 96  # Same shortlist budget as local play.

LOG = logging.getLogger('lichess-bot')


def ready_for_game():
    """DarkWake may resume network threads while the MacBook lid is closed."""
    if sys.platform != 'darwin':
        return True
    try:
        text = subprocess.check_output(
            ['/usr/sbin/ioreg', '-r', '-k', 'AppleClamshellState', '-d', '1'],
            timeout=2, text=True, errors='replace')
    except (OSError, subprocess.SubprocessError):
        LOG.warning('Cannot read lid state, pausing new games')
        return False
    # Desktop Macs have no lid property.
    return not re.search(r'"AppleClamshellState"\s*=\s*Yes', text)


def hold_awake():
    """Release the idle sleep assertion at game end or on bot exit."""
    if sys.platform == 'darwin':
        import os
        try:
            return subprocess.Popen(['/usr/bin/caffeinate', '-i', '-w', str(os.getpid())])
        except OSError:
            LOG.warning('Could not prevent idle sleep during game')


class API:
    def __init__(self, token):
        self.headers = {'Authorization': 'Bearer ' + token, 'Accept': 'application/json'}

    def open(self, path, post=False, data=None):
        return urlopen(
            Request(
                'https://lichess.org' + path,
                headers=self.headers,
                data=urlencode(data).encode() if data is not None else (b'' if post else None),
                ),
            timeout=30,
        )

    def request(self, path, post=False, data=None):
        with self.open(path, post, data) as response:
            return json.load(response)

    def stream(self, path):
        with self.open(path) as response:
            for line in response:
                if line.strip():
                    yield json.loads(line)


def policy_move(bot, board, depth=DEFAULT_DEPTH, deadline=None, extend=False, soft_deadline=None):
    options = {'extend_search': True} if extend else {}
    if soft_deadline is not None:
        options['soft_deadline'] = soft_deadline
    return bot.get_best_move_from_model(board, top_n=3, depth=depth, deadline=deadline, **options)


def choose_move(bot, board, strategy='mcts', simulations=4000, *, deadline=None, depth=DEFAULT_DEPTH, extend=False, soft_deadline=None):
    if strategy not in ('model', 'mcts', 'hybrid', 'stockfish') or (strategy != 'model' and simulations < 1):
        raise ValueError('Expected model, hybrid or mcts with positive simulations')
    bot.is_white = board.turn
    bot.board = board
    config = getattr(bot, 'opening_config', None)
    bot.last_book_move = book_move(board, config, getattr(bot, "model_id", None),
                                   getattr(bot, "book_opponent", None)) if isinstance(config, tuple) else None
    if bot.last_book_move is not None:
        proposed = bot.last_book_move
        bot.last_book_move = validate_book(bot, board, config, proposed, deadline)
        if proposed != bot.last_book_move:
            LOG.info("Book override ply=%s %s -> %s", board.ply()+1, proposed, bot.last_book_move)
        bot.mcts.reset_tree()
        return bot.last_book_move
    if strategy == 'hybrid':
        exact, bot.last_mate = root_solution(board, depth, deadline, getattr(bot, 'cancel_event', None))
        if exact is not None:
            bot.last_depth, bot.last_target, bot.last_widths = 0, depth, (0, 0)
            bot.last_search = {'table_hits': 1}
            bot.mcts.last_simulations = 0
            bot.mcts.reset_tree()
            return exact
        # Leave at least 75% of the budget for the neural alpha-beta search.
        now = time.monotonic()
        remaining = None if deadline is None else deadline - now
        shortlist = None
        bot.mcts.last_simulations = 0
        if depth > 1 and (remaining is None or remaining >= .4):
            cutoff = None if remaining is None else now + remaining * .25
            shortlist = bot.mcts.shortlist(board, min(simulations, HYBRID_CAP), 3, deadline=cutoff)
        move = bot.get_best_move_from_model(board, top_n=3, depth=depth, deadline=deadline,
                                            extend_search=extend, shortlist=shortlist, soft_deadline=soft_deadline)
        mate = bot.last_mate
    elif strategy == 'stockfish':
        move = bot.get_best_move_from_stockfish(board, depth=depth, deadline=deadline)
        mate = bot.last_mate
    elif strategy == 'model':
        move = policy_move(bot, board, depth, deadline, extend, soft_deadline)
        mate = bot.last_mate
    else:
        move = bot.mcts.search(board, simulations=simulations, add_noise=False,
                               deadline=deadline, mate_depth=depth)
        mate = bot.mcts.last_mate
    if mate:
        LOG.info('Forced mate in %d: %s', mate[1], move)
    return move


def search_plan(state, color, depth, simulations, *, previous_extra=0):
    """Return seconds, target plies and simulation cap. Lichess clocks are ms."""
    if timing.backend is not None:
        return timing.backend.search_plan(timing.clocks(state, color), depth, simulations, previous_extra)
    side, other = ('w', 'b') if color else ('b', 'w')
    remaining = state.get(side + 'time')
    if remaining is None:
        return None, depth, simulations
    usable = max(0, remaining - 500) / 1000
    inc = (state.get(side + 'inc') or 0) / 1000
    base = min(usable / 5, usable / 35 + 0.75 * inc)
    opponent = state.get(other + 'time')
    if opponent is None or usable < 30:
        return base, depth, simulations

    # Credit both players with ten future increments. A short clock with a
    # large increment is less vulnerable than the same clock in sudden death.
    rival = opponent / 1000
    rival_inc = (state.get(other + 'inc', inc * 1000) or 0) / 1000
    lead = usable - rival
    ratio = (usable + 10 * inc) / max(1, rival + 10 * rival_inc)
    # Different entry and exit thresholds avoid switching tiers after each move.
    if lead >= 60 and ratio >= 3:
        factor, extra = 2, 4
    elif (lead >= 55 and ratio >= 1.45) or (previous_extra >= 3 and lead >= 40 and ratio >= 1.30):
        factor, extra = 1.8, 3
    elif (lead >= max(20, 3 * rival_inc) and ratio >= 1.20) or (previous_extra >= 2 and lead >= 10 and ratio >= 1.08):
        factor, extra = 1.5, 2
    else:
        return base, depth, simulations
    # Taper the extra time as the clocks converge, keeping a network reserve.
    budget = min(usable / 5, base * factor, base + 6, base + lead / 8)
    return budget, depth + extra, int(simulations * factor)


def clock_limits(state, color, depth, simulations, strategy, previous_extra=0, *, board=None):
    """Normal and maximum seconds, with a network reserve even on unstable roots."""
    if timing.backend is not None and (board is None or timing.standard(board)):
        result = timing.backend.clock_limits(
            timing.clocks(state, color), depth, simulations, previous_extra, strategy == 'mcts',
            timing.key(board) if board is not None else None)
        if result is not None:
            return result
    base, target, cap = search_plan(state, color, depth, simulations, previous_extra=previous_extra)
    side = 'w' if color else 'b'
    if base is not None and state.get(side + 'inc') == 2000 and base >= .35:
        # Keep a bank for long games. Use only a fraction of a large lead.
        remaining = state[side + 'time'] / 1000
        rival = state.get('btime' if color else 'wtime')
        lead = max(0., remaining - rival / 1000) if rival is not None else 0.
        # Interpolate through 5/7/9/12/15 seconds at leads of 0/20/40/60/90.
        ceiling = (5 + .10 * min(lead, 40) + .15 * min(max(lead - 40, 0), 20)
                   + .10 * min(max(lead - 60, 0), 30))
        maximum = min(ceiling, 1.3 + .16 * max(0, remaining - 30), (remaining - .5) / 5)
        if remaining <= 30:
            maximum = min(maximum, remaining / 10)
        if strategy == 'mcts' or depth <= 1:
            # Spend a fraction of a real lead on conversion or a threatened king.
            # Taper to zero before the clocks meet and keep 45s in reserve.
            if (strategy == 'mcts' and board is not None and rival and lead > 20
                    and remaining >= 60 and depth > 1 and board.legal_moves.count() > 1
                    and (board.occupied.bit_count() <= 14 or board.is_check()
                         or max(pressure(board, True), pressure(board, False)) >= 3)):
                extra = min(3., (lead - 20) * .2)
                maximum = max(maximum, min(maximum + extra, remaining - 45, (remaining - .5) / 5, 15.))
                target = max(target, depth + (3 if lead >= 30 else 2))
                cap = max(cap, int(simulations * (1.5 + extra / 6)))
            return None, maximum, depth if strategy != 'mcts' else target, cap
        extra = sum(lead >= threshold for threshold in (20, 30, 40, 50, 60, 90))
        target = depth + min(extra, max(0, 11 - depth)) if remaining > 30 else depth
        return .8 * maximum, maximum, target, cap
    if base is None or strategy == 'mcts' or depth <= 1 or base < .35:
        return None, base, depth if depth == 1 and strategy != 'mcts' else target, cap
    remaining = state['wtime' if color else 'btime'] / 1000
    maximum = min((remaining - .5) / 5, base * 1.35, base + 3)
    return base, maximum, target, cap


def opening_budget(state, color, budget):
    """Spend up to 18 seconds after book exit, tapering when behind."""
    if timing.backend is not None:
        return timing.backend.opening_budget(timing.clocks(state, color), budget)
    side, other = ('w', 'b') if color else ('b', 'w')
    own = state.get(side + 'time', 0) / 1000
    rival = state.get(other + 'time', 0) / 1000
    if budget is None or state.get(side + 'inc') != 2000 or own <= 90 or rival <= 0:
        return None
    limit = min(18., own - 90., 18. - max(0., rival - own) * .15)
    return limit if limit > budget else None


def middlegame_push(board, state, used, budget):
    """One full MCTS search per phase, only with a healthy blitz clock."""
    if budget is not None and timing.standard(board):
        mask = sum(1 << phase for phase in (1, 2, 3) if phase in used)
        return timing.backend.middle_push(timing.key(board), board.fullmove_number,
                                          timing.clocks(state, board.turn), mask, budget)
    turn = board.fullmove_number
    if (budget is None or not 16 <= turn <= 40 or board.occupied.bit_count() < 12
            or not board.queens or board.legal_moves.count() < 2):
        return None
    phase = 1 if turn <= 27 else 2 if turn <= 31 else 3
    if phase in used:
        return None
    side, other = ('w', 'b') if board.turn else ('b', 'w')
    own = state.get(side + 'time', 0) / 1000
    rival = state.get(other + 'time', 0) / 1000
    if state.get(side + 'inc') != 2000 or own < 90 or rival <= 0 or own < rival:
        return None
    risk = pressure(board, board.turn)
    heavy = (board.queens | board.rooks) & board.occupied_co[board.turn]
    attacked = any(board.is_attacked_by(not board.turn, sq) for sq in chess.scan_forward(heavy))
    if not (board.is_check() or risk >= 3 or (risk >= 2 and pressure(board, not board.turn) >= 2)
            or (attacked and (phase == 1 or risk >= 2)) or turn in (27, 31, 40)
            or trap_threats(board)):
        return None
    # Retain at least 75 seconds and spend at most 40% of the lead on top of 10s.
    limit = min(24., own - 75., 10. + .4 * (own - rival))
    return phase, max(budget, limit)


def search_budget(state, color):
    return search_plan(state, color, DEFAULT_DEPTH, 4000)[0]


def board_from_state(initial_fen, state, variant=None):
    board = initial_board(initial_fen, variant)
    for uci in state.get('moves', '').split():
        board.push_uci(uci)
    return board


def challenge_allowed(challenge, allow_rated=False):
    """Incoming games have no rating or time-control filter."""
    return ((challenge.get('variant') or {}).get('key') == 'standard'
            and (allow_rated or not challenge.get('rated', False)))


CLOCKS = {
    "1+0": (60, 0, "bullet"),
    "3+2": (180, 2, "blitz"),
    "10+0": (600, 0, "rapid"),
    "30+0": (1800, 0, "classical"),
    "30+20": (1800, 20, "classical"),
}


def isolated_bot(source):
    """Reuse read-only network weights but never another game's mutable search state."""
    bot = copy.copy(source)
    bot.mcts = copy.copy(source.mcts)
    bot.mcts.reset_tree()
    bot.mcts.retain_root = False
    bot.mcts._cache = bot.mcts.new_cache() if hasattr(type(bot.mcts), "new_cache") else {}
    bot._recent_predictions = {}
    bot.last_search = {}
    bot.last_iterations = []
    bot.last_mate = bot.mcts.last_mate = None
    bot.cancel_event = bot.mcts.cancel_event = None
    return bot


class Ponder:
    """Speculative lines share a time budget and immutable weights, with private trees."""
    def __init__(self, runner, board, seconds, depth, simulations, live=None):
        self.live = live if live is not None else runner.bot
        self.runner = runner
        self.board = board.copy()
        self.until = time.monotonic() + seconds
        self.depth, self.simulations = depth, simulations
        self.cancel = threading.Event()
        self.done = threading.Event()
        self.result = None
        self.results = {}
        self.lock = threading.Lock()
        self.policy = ()
        self.shares = weights(seconds, getattr(self.live.mcts, 'opponent_profile', {}) or {})
        root = getattr(self.live.mcts, '_root', None)
        expected = getattr(self.live.mcts, '_expected', None)
        self.tree = []
        if (root is not None and expected is not None and expected.fen() == board.fen()
                and expected.move_stack == board.move_stack):
            self.tree = [c.move for c in sorted(root.children, key=lambda n: -n.visit_count)
                         if c.visit_count and c.move in board.legal_moves]

    def forecast(self):
        with self.lock:
            return self.policy, tuple(self.results)

    def run(self):
        try:
            if self.cancel.is_set() or self.runner.stop.is_set():
                return
            base = self.board.copy()
            predictor = isolated_bot(self.live)
            prediction = predictor._predict_policy(base, {})
            _, top = predictor._top_legal_model_moves(base, prediction, 5)
            with self.lock:
                self.policy = tuple(top)
            options = list(dict.fromkeys(self.tree[:1] + top[:1] + self.tree[1:2] + top[1:]))
            options = options[:len(self.shares)]
            shares = self.shares[:len(options)]
            def line(index, reply, queue=None, budget=None):
                now = time.monotonic()
                if self.cancel.is_set() or self.runner.stop.is_set() or now >= self.until:
                    return
                board = base.copy()
                board.push(reply)
                if board.is_game_over():
                    return
                stop = (now + (self.until - now) * shares[index] / sum(shares[index:])
                        if budget is None else min(self.until, now + budget))
                bot = isolated_bot(predictor)
                bot.mcts.shared_queue = queue
                # Keep the whole vote until we know whether the server reply
                # matches and the live search needs more simulations.
                bot.mcts.retain_root = self.runner.strategy == 'mcts'
                bot.cancel_event = bot.mcts.cancel_event = self.cancel
                try:
                    move = choose_move(bot, board, self.runner.strategy, self.simulations,
                                       deadline=stop, depth=self.depth,
                                       soft_deadline=stop if self.depth > 1 else None)
                except TimeoutError:
                    return
                finally:
                    bot.mcts.shared_queue = None
                if self.cancel.is_set() or move not in board.legal_moves:
                    return
                if bot.last_book_move or (self.runner.strategy == 'mcts' and bot.mcts.last_mate) or (
                        self.runner.strategy != 'mcts' and bot.last_mate):
                    complete = True
                elif self.runner.strategy == 'mcts':
                    complete = bot.mcts.last_locked or bot.mcts.last_simulations >= self.simulations
                else:
                    complete = bot.last_depth >= self.depth
                if complete and bot.mcts.retain_root and bot.mcts._root is not None:
                    bot.mcts.advance(move)
                    bot.mcts._expected = board.copy()
                    bot.mcts._expected.push(move)
                result = (move, complete, bot)
                with self.lock:
                    self.results[reply] = (board, result)
                    if index == 0 or self.result is None:
                        self.board, self.result = board, result
                stats = getattr(bot.mcts, 'last_review', {}) if not bot.last_book_move else {}
                LOG.info("Ponder line=%d expected=%s response=%s complete=%s overrides=%s",
                         index + 1, reply, move, complete,
                         stats.get('overrides', []) if isinstance(stats, dict) else [])

            workers = getattr(self.live.mcts, 'ponder_workers', 1)
            shared = self.runner.inference if self.runner.strategy == 'mcts' else None
            if self.runner.strategy == 'mcts' and isinstance(workers, int) and workers > 1 and len(options) > 1:
                from concurrent.futures import ThreadPoolExecutor
                from search.shared_inference import SharedInference
                count = min(len(options), workers)
                # Weighted waves reserve time for lower-ranked predictions.
                from contextlib import nullcontext
                session = (nullcontext(shared.lane(0)) if shared is not None else
                           SharedInference(predictor.mcts.model, predictor.mcts.device))
                with session as queue, \
                        ThreadPoolExecutor(count, thread_name_prefix='ponder') as pool:
                    for start in range(0, len(options), count):
                        if self.cancel.is_set() or self.runner.stop.is_set():
                            break
                        group = range(start, min(start + count, len(options)))
                        remaining = self.until - time.monotonic()
                        if remaining <= 0:
                            break
                        scale = remaining / sum(max(shares[i:i+count]) for i in range(start, len(options), count))
                        futures = [pool.submit(line, i, options[i], queue, scale * shares[i]) for i in group]
                        for future in futures:
                            future.result()
                if shared is None:
                    LOG.info('Ponder inference batches=%d positions=%d duplicates=%d',
                             queue.batches, queue.rows, queue.reused)
            else:
                for index, reply in enumerate(options):
                    line(index, reply, shared.lane(0) if shared is not None else None)
        except Exception:
            LOG.exception('Ponder failed; using regular search')
        finally:
            self.done.set()

    def consume(self, board, depth, simulations, *, cache_only=False):
        self.cancel.set()
        if not board.move_stack:
            return None
        with self.lock:
            entry = self.results.get(board.peek())
        if not entry:
            return None
        predicted, (move, complete, bot) = entry
        if (predicted.move_stack != board.move_stack or predicted.fen() != board.fen()
                or predicted.root().fen() != board.root().fen()):
            return None
        if move not in board.legal_moves:
            return None
        live = self.live
        live._recent_predictions = bot._recent_predictions
        if self.runner.strategy != 'model':
            # Cached predictions remain useful even without a transferable tree.
            for key, value in bot.mcts._cache.items():
                live.mcts._store(key, value)
        if (self.runner.strategy == 'mcts' and not complete and live.mcts.reuse_tree
                and bot.mcts._root is not None and bot.mcts._expected is None
                and bot.mcts._root_key == live.mcts._position_key(board)):
            # The published worker is finished. Transfer ownership only if
            # this line has more visits than the live reply subtree.
            prior = live.mcts._root
            if prior is not None and live.mcts._expected is not None:
                prior = next((c for c in prior.children if c.move == board.peek()), None)
            if prior is None or prior.visit_count < bot.mcts._root.visit_count:
                live.mcts.reset_tree()
                live.mcts._root, live.mcts._root_key = bot.mcts._root, bot.mcts._root_key
                bot.mcts.reset_tree()
        if cache_only:
            return None
        if self.runner.strategy == 'hybrid' and not (bot.last_book_move or bot.last_mate):
            complete = complete and bot.mcts.last_simulations >= min(simulations, HYBRID_CAP)
        reached = self.depth
        if self.runner.strategy != 'mcts':
            reached = depth if bot.last_book_move or bot.last_mate else bot.last_depth
        if complete and depth <= reached and (self.runner.strategy != 'mcts' or simulations <= self.simulations):
            live.board, live.is_white = board, board.turn
            live.mcts.reset_tree()
            if self.runner.strategy == 'mcts' and bot.mcts._expected is not None:
                # The worker is finished and the full predicted history matched.
                live.mcts._root, live.mcts._expected = bot.mcts._root, bot.mcts._expected
                bot.mcts.reset_tree()
            return move
        return None


class Runner:
    def __init__(self, api, bot, account_id, allow_rated=False, auto_challenge=False, strategy='mcts', simulations=4000, depth=DEFAULT_DEPTH, clock=None, ponder_seconds=0, history=None, max_games=1):
        self.api, self.bot, self.account_id = api, bot, account_id
        if max_games < 1:
            raise ValueError('max_games must be positive')
        self.max_games = max_games
        self.inference = None
        self.allow_rated = allow_rated or auto_challenge
        self.auto_challenge = auto_challenge
        self.clock = clock
        self.ponder_seconds = ponder_seconds
        self.ponder_worker = None
        self.current_ponder = None
        self.strategy = strategy
        self.simulations = simulations
        self.depth = depth
        self.history = history or History()
        self.early_status = {}
        self.next_challenge = 0
        self.connected = False
        self.active = set()
        self.pending = None
        self.pending_until = 0
        self.lock = threading.Lock()
        self.searching = set()
        self.stop = threading.Event()

    def full(self):
        # Caller holds self.lock. Reservations are handled separately by pending.
        return len(self.active) >= self.max_games

    def game(self, game_id, live=None):
        bot = live if live is not None else self.bot
        awake = hold_awake()
        previous_extra = 0
        used_pushes = set()
        first_search_ply = None
        forecasts = {}
        previous_clock = None
        blitz = False
        ponder = None
        try:
            while not self.stop.is_set():
                try:
                    if ponder:
                        ponder.cancel.set()
                        ponder = None
                    color, initial_fen, variant = None, 'startpos', None
                    submitted = None
                    if hasattr(bot, 'mcts') and bot.mcts is not None:
                        bot.mcts.reset_tree()
                    for event in self.api.stream('/api/bot/game/stream/' + game_id):
                        if self.stop.is_set():
                            return
                        if event['type'] == 'gameFull':
                            color = event['white'].get('id', '').lower() == self.account_id
                            player = event.get('black' if color else 'white') or {}
                            opponent = player.get('id')
                            is_bot = player.get('title') == 'BOT'
                            bot.book_opponent = opponent
                            clock = event.get('clock') or {}
                            speed = event.get('speed') or (event.get('perf') or {}).get('key') or (
                                'correspondence' if event.get('daysPerTurn') else 'blitz')
                            rated = event.get('rated', False)
                            previous_clock = None
                            if self.strategy == 'mcts' and getattr(bot, 'mcts', None) is not None:
                                bot.mcts.opponent_profile = {}
                            if self.strategy == 'mcts' and opponent and getattr(bot, 'mcts', None) is not None:
                                profile = self.history.profile(opponent, speed)
                                bot.mcts.opponent_profile = dict(profile, rating=player.get('rating') or 0)
                                LOG.info('%s opponent=%s profile=%s', game_id, opponent, profile)
                            variant = (event.get('variant') or {}).get('key')
                            initial_fen = event.get('initialFen', 'startpos')
                            state = event['state']
                            # A first gameFull can omit clock metadata. Never infer
                            # incoming time controls from the outgoing --clock.
                            initial = clock.get('initial')
                            if initial is None and not state.get('moves'):
                                initial = state.get('wtime')
                            blitz = speed == 'blitz' and initial == 180000
                        elif event['type'] == 'gameState':
                            state = event
                        else:
                            continue
                        if previous_clock and len(state.get('moves', '').split()) == previous_clock[0] + 1:
                            index, fen, old = previous_clock
                            other = 'b' if color else 'w'
                            current = state.get(other + 'time')
                            elapsed_ms = None
                            if current is not None and old is not None and index >= 2:
                                elapsed_ms = max(0, old + (state.get(other + 'inc') or 0) - current)
                            policy, prepared = ponder.forecast() if ponder else ((), ())
                            forecasts[index] = (fen, policy, prepared, elapsed_ms)
                        if state.get('status') not in ('created', 'started'):
                            LOG.info('Game %s finished: %s', game_id, state.get('status'))
                            if (color is not None and is_bot and opponent and
                                    (state.get('winner') or state.get('status') in ('draw', 'stalemate'))):
                                winner = state.get('winner')
                                score = float(winner == ('white' if color else 'black')) if winner else .5
                                final = board_from_state(initial_fen, state, variant)
                                self.history.finished(game_id, opponent, speed if rated else 'casual', score,
                                                      player.get('rating'), observation=observe(final, color, forecasts),
                                                      category=speed)
                            if state.get('status') and getattr(self, 'review_games', False):
                                from evaluation.benchmarks.postgame import enqueue
                                enqueue(game_id, initial_fen, state, color, variant)
                            return
                        if color is None:
                            continue
                        started = time.monotonic()
                        board = board_from_state(initial_fen, state, variant)
                        moves = state.get('moves', '')
                        if board.turn != color or board.is_game_over() or submitted == moves:
                            continue
                        normal, budget, depth, simulations = clock_limits(
                            state, color, self.depth, self.simulations, self.strategy, previous_extra, board=board)
                        push = opening_limit = None
                        config = getattr(bot, 'opening_config', None)
                        # Arm before choose_move: only it knows whether the book has an entry.
                        opening_index = (0 if first_search_ply is None else
                                         (board.ply() - first_search_ply) // 2)
                        opening_window = (blitz and self.strategy == 'mcts'
                                          and isinstance(config, tuple) and config[0] != 'off'
                                          and 0 <= opening_index < 5)
                        if opening_window:
                            opening_limit = opening_budget(state, color, budget)
                        if opening_limit:
                            budget = opening_limit
                        elif blitz and self.strategy == 'mcts' and not opening_window:
                            push = middlegame_push(board, state, used_pushes, budget)
                            if push:
                                _, budget = push
                        full_search = bool(push or opening_limit)
                        LOG.info('%s ply=%d clock=%sms budget=%s', game_id, board.ply()+1,
                                 state.get('wtime' if color else 'btime'), budget)
                        with self.lock:
                            self.searching.add(game_id)
                            active_count, busy_count = len(self.active), len(self.searching)
                            if self.current_ponder:
                                self.current_ponder.cancel.set()
                        if self.strategy == 'mcts' and self.inference is not None:
                            plan = allocate(board, speed, state.get('wtime' if color else 'btime'),
                                            simulations, self.bot.mcts.tree_workers, active_count, busy_count)
                            simulations = plan.simulations
                            bot.mcts.tree_workers = plan.tree_workers
                            bot.mcts.shared_queue = self.inference.lane(plan.priority) if active_count > 1 else None
                            LOG.info('%s active=%d searching=%d priority=%d sims=%d tree_workers=%d',
                                     game_id, active_count, busy_count, plan.priority, simulations, plan.tree_workers)
                        previous_extra = depth - self.depth
                        deadline = None if budget is None else started + budget
                        if self.strategy == 'mcts':
                            bot.mcts.clock_ms = state.get('wtime' if color else 'btime')
                            bot.mcts.post_book = opening_window
                        if ponder and budget is not None:
                            ponder.done.wait(min(.015, budget * .02))
                        search_start = time.monotonic()
                        try:
                            # Reuse shallow hits as cached evaluations when there is time to go deeper.
                            required = depth + 2 if normal is not None and normal > self.ponder_seconds else depth
                            move = (ponder.consume(board, required, simulations, cache_only=full_search)
                                    if ponder else None)
                            ponder = None
                            ponder_hit = move is not None
                            if ponder_hit:
                                mode = f'{self.strategy} ponder hit'
                            else:
                                bot.mcts.full_search = full_search
                                try:
                                    # Stay in search after leaving the book, even on a transposition.
                                    if opening_window and first_search_ply is not None:
                                        bot.opening_config = ('off', config[1])
                                    move = choose_move(bot, board, self.strategy, simulations,
                                                       deadline=deadline, depth=depth, extend=previous_extra > 0,
                                                       soft_deadline=None if normal is None else started + normal)
                                finally:
                                    if opening_window:
                                        bot.opening_config = config
                                    bot.mcts.full_search = False
                                if push and bot.last_book_move is None and bot.mcts.last_simulations:
                                    used_pushes.add(push[0])
                                    LOG.info('%s full MCTS phase=%s move=%d sims=%d/%d budget=%.2fs',
                                             game_id, push[0], board.fullmove_number,
                                             bot.mcts.last_simulations, simulations, budget)
                                if bot.last_book_move is not None:
                                    name, count = bot.opening_config
                                    mode = f'book {name} move={board.fullmove_number}/{count}'
                                elif self.strategy == 'mcts':
                                    mode = f'mcts {bot.mcts.last_simulations}/{simulations}, mate target={bot.mcts.last_mate_target} completed={bot.mcts.last_mate_completed} syzygy={bot.mcts.last_table_hits}'
                                    mode += f' reused={bot.mcts.last_reused} puct={bot.mcts.last_puct} q_batches={bot.mcts.last_q_batches} locked={bot.mcts.last_locked}'
                                    stages = ('driver', 'runner', 'review')
                                    active = [stage for stage in stages
                                              if getattr(bot.mcts, 'last_native_' + stage, False) is True]
                                    mode += ' rust=' + ('+'.join(active) or 'none')
                                    sizes = getattr(bot.mcts, 'last_batch_sizes', None)
                                    if isinstance(sizes, dict) and sizes and bot.mcts.last_simulations:
                                        mode += f' batches={sum(sizes.values())} avg_visits={bot.mcts.last_simulations / sum(sizes.values()):.1f} max_visits={max(sizes)}'
                                    if isinstance(bot.mcts.last_review, dict) and bot.mcts.last_review:
                                        stats = bot.mcts.last_review
                                        if stats.get('overrides'):
                                            LOG.info("%s ply=%d overrides=%s decision=%s", game_id,
                                                     board.ply()+1, stats['overrides'],
                                                     stats.get('conflict', stats.get('reason')))
                                        mode += f' review={stats}'
                                elif bot.last_mate:
                                    mode = f'{self.strategy} mate in {bot.last_mate[1]}'
                                else:
                                    root_n, reply_n = bot.last_widths
                                    mode = (f'{self.strategy} depth={bot.last_depth}/{bot.last_target} base={self.depth} '
                                            f'root_n={root_n} reply_cap={reply_n}')
                                    if normal is not None:
                                        mode += f' normal={normal:.3f}s extensions={bot.last_search.get("time_extensions", 0)}'
                                if self.strategy == 'hybrid' and bot.last_book_move is None:
                                    mode += f' mcts={bot.mcts.last_simulations}/{min(simulations, HYBRID_CAP)}'
                        finally:
                            with self.lock:
                                self.searching.discard(game_id)
                        if self.stop.is_set():
                            return
                        LOG.info('%s clocks (ms): white=%s black=%s', game_id, state.get('wtime'), state.get('btime'))
                        if move is None or move not in board.legal_moves:
                            raise ValueError('Model returned an illegal move')
                        safe = prevent_stalemate(board, move)
                        if safe != move:
                            LOG.warning('%s: final safety check %s -> %s', game_id, move, safe)
                            bot.mcts.reset_tree()
                            move = safe
                        elapsed = time.monotonic() - started
                        wait = search_start - started
                        LOG.info('%s wait=%.3fs compute=%.3fs', game_id, wait, elapsed - wait)
                        self.api.request(f'/api/bot/game/{game_id}/move/{move.uci()}', post=True)
                        LOG.info('%s move confirmed in %.3fs', game_id, time.monotonic() - started)
                        submitted = moves
                        if opening_window and not ponder_hit and not bot.last_book_move:
                            if first_search_ply is None:
                                first_search_ply = board.ply()
                            if opening_limit:
                                LOG.info('%s post-book MCTS %d/5 sims=%d/%d budget=%.2fs',
                                         game_id, opening_index + 1, bot.mcts.last_simulations,
                                         simulations, budget)
                        after = board.copy()
                        after.push(move)
                        previous_clock = (len(after.move_stack), after.fen(), state.get('btime' if color else 'wtime'))
                        if (self.ponder_seconds and not self.stop.is_set() and
                                (budget is None or budget - elapsed > -0.1) and
                                (state.get('wtime' if color else 'btime') or 0) > 5000):
                            with self.lock:
                                if (not self.searching and not after.is_game_over()
                                        and not (self.ponder_worker and self.ponder_worker.is_alive())):
                                    if self.strategy == 'mcts':
                                        bot.mcts.post_book = opening_window and (first_search_ply is None or opening_index < 4)
                                        if bot.mcts.clock_ms is not None:
                                            bot.mcts.clock_ms = max(0, bot.mcts.clock_ms - int(elapsed * 1000))
                                    ponder = Ponder(self, after, self.ponder_seconds, depth, simulations, bot)
                                    self.current_ponder = ponder
                                    self.ponder_worker = threading.Thread(target=ponder.run, daemon=True, name='ponder')
                                    self.ponder_worker.start()
                        LOG.info('%s: %s (%s, %.3fs, budget=%s)', game_id, move.uci(), mode,
                                 elapsed, 'none' if budget is None else f'{budget:.3f}s')
                except HTTPError as exc:
                    if ponder:
                        ponder.cancel.set()
                    if exc.code in (401, 403, 404):
                        LOG.error('Game %s: HTTP %s; stopping stream', game_id, exc.code)
                        return
                    LOG.warning('Game %s: HTTP %s; reconnecting', game_id, exc.code)
                    self.stop.wait(60 if exc.code == 429 else 3)
                except (URLError, OSError, ValueError):
                    if self.stop.is_set():
                        return
                    if ponder:
                        ponder.cancel.set()
                    LOG.warning('Game %s: stream interrupted; reconnecting', game_id)
                    self.stop.wait(3)
        finally:
            if ponder:
                ponder.cancel.set()
            with self.lock:
                self.searching.discard(game_id)
                self.active.discard(game_id)
            if awake is not None:
                awake.terminate()
                awake.wait()

    def outgoing(self):
        challenges = self.api.request('/api/challenge').get('out')
        if not isinstance(challenges, list):
            raise ValueError('Missing outgoing challenge list')
        return challenges

    def restore_games(self):
        games = self.api.request('/api/account/playing').get('nowPlaying')
        if not isinstance(games, list):
            raise ValueError('Missing active game list')
        for game in games:
            self.event({'type': 'gameStart', 'game': {'id': game['gameId']}})
        # Reconnect every game already started, even after lowering the limit.
        with self.lock:
            return len({g['gameId'] for g in games} | self.active) >= self.max_games

    def event(self, event):
        kind = event.get('type')
        if kind == 'gameStart':
            game_id = event['game']['id']
            with self.lock:
                if game_id in self.active:
                    return
                if self.pending == 'creating':
                    self.early_status[game_id] = 'accepted'
                self.history.resolve(game_id, 'accepted')
                if self.pending == game_id:
                    self.pending = None
                if self.full():
                    LOG.warning('Following existing game %s above --max-games, pausing new challenges', game_id)
                if self.current_ponder:
                    self.current_ponder.cancel.set()
                self.active.add(game_id)
            LOG.info('Following https://lichess.org/%s', game_id)
            live = isolated_bot(self.bot)
            if self.inference is not None:
                live.cancel_event = live.mcts.cancel_event = self.stop
            threading.Thread(target=self.game, args=(game_id, live), daemon=True).start()
        elif kind in ('challengeCanceled', 'challengeDeclined'):
            status = 'declined' if kind == 'challengeDeclined' else 'canceled'
            with self.lock:
                if self.pending == 'creating':
                    self.early_status[event['challenge']['id']] = status
                self.history.resolve(event['challenge']['id'], status)
                if self.pending == event['challenge']['id']:
                    self.pending = None
        elif kind == 'challenge':
            challenge = event['challenge']
            if challenge.get('challenger', {}).get('id', '').lower() == self.account_id:
                return
            ready = ready_for_game()
            with self.lock:
                busy = not ready or self.full() or (self.pending is not None
                        and (self.auto_challenge or time.monotonic() < self.pending_until))
                accept = not busy and challenge_allowed(challenge, self.allow_rated)
            if accept:
                accept = not self.restore_games() and not self.outgoing()
                if accept and not self.auto_challenge:
                    with self.lock:
                        if time.monotonic() >= self.pending_until:
                            self.pending = None
            with self.lock:
                accept = accept and not self.full() and self.pending is None
                if accept:
                    self.pending = challenge['id']
                    self.pending_until = time.monotonic() + 25
            action = 'accept' if accept else 'decline'
            self.api.request(f"/api/challenge/{challenge['id']}/{action}", post=True)
            LOG.info('Challenge %s: %s', challenge['id'], action)


    def auto_step(self):
        now = time.monotonic()
        with self.lock:
            if not self.connected or self.full() or now < self.next_challenge:
                return
            self.next_challenge = now + 25

        if self.restore_games():
            return

        outgoing = self.outgoing()
        ready = ready_for_game()
        if outgoing:
            with self.lock:
                expired = self.pending is not None and now >= self.pending_until
            if expired or not ready:
                for challenge in outgoing:
                    if challenge["id"] != self.pending:
                        continue
                    self.api.request('/api/challenge/' + challenge['id'] + '/cancel', post=True)
                    self.history.resolve(challenge['id'], 'canceled' if not ready else 'expired')
                with self.lock:
                    self.pending = None
                LOG.info('Unanswered challenge canceled; next opponent after cooldown')
            else:
                with self.lock:
                    if self.pending is None:
                        self.pending = outgoing[0]['id']
                        self.pending_until = now + 25
            return

        with self.lock:
            if self.pending:
                if now >= self.pending_until:
                    # Missing from outgoing may mean accepted. Let gameStart
                    # arrive and recheck playing on the next pass.
                    self.pending = None
                return

        if not ready:
            LOG.info('Auto-challenge paused while MacBook lid is closed or unavailable')
            return
        account = self.api.request('/api/account')
        limit, increment, speed = CLOCKS[self.clock or "3+2"]
        rating = account.get('perfs', {}).get(speed, {}).get('rating', 1500)
        # The default 100 results can exhaust the local cooldown pool.
        choice = self.history.choose(self.api.stream('/api/bot/online?nb=512'), self.account_id, rating, speed)
        if not choice:
            # Poll less often when the entire online pool is unavailable.
            with self.lock:
                self.next_challenge = time.monotonic() + 60
            return
        opponent, strength = choice
        # The online stream can be slow. Refresh both states before committing.
        if (not ready_for_game() or self.outgoing()
                or self.restore_games()):
            return
        with self.lock:
            if not self.connected or self.full() or self.pending or self.stop.is_set():
                return
            attempt = self.history.reserve(opponent, speed, strength)
            if attempt is None:
                return
            self.early_status.clear()
            self.pending = 'creating'
            self.pending_until = now + 25

        LOG.info('Challenging %s (%d, gap %+d): rated standard %s (%s)',
                 opponent, strength, strength-rating, self.clock or '3+2', speed)
        response = self.api.request(
            '/api/challenge/' + quote(opponent, safe=''),
            post=True,
            data={
                'rated': 'true',
                'clock.limit': limit,
                'clock.increment': increment,
                'color': 'random',
                'variant': 'standard',
            },
            )
        identifier = response.get('challenge', response).get('id')
        if identifier:
            self.history.sent(attempt, identifier)
            if response.get('challenge', response).get('status') == 'accepted':
                self.history.resolve(identifier, 'accepted')
        with self.lock:
            early = self.early_status.pop(identifier, None)
            if early:
                self.history.resolve(identifier, early)
            if self.pending == 'creating':
                self.pending = None if early else identifier
                self.pending_until = time.monotonic() + 25
        LOG.info('Challenge sent to %s; waiting for acceptance', opponent)

    def auto_loop(self):
        while not self.stop.wait(5):
            try:
                self.auto_step()
            except HTTPError as exc:
                LOG.warning('Auto-challenge HTTP %s; backing off', exc.code)
                with self.lock:
                    self.next_challenge = time.monotonic() + (300 if exc.code == 429 else 50)
                if exc.code in (401, 403):
                    LOG.error('Auto-challenge stopped: check token challenge:write permission')
                    return
            except (URLError, OSError, ValueError):
                LOG.warning('Auto-challenge connection failed; will reconcile before retry')

    def run(self):
        if self.auto_challenge:
            threading.Thread(target=self.auto_loop, daemon=True).start()
        while not self.stop.is_set():
            try:
                with self.api.open('/api/stream/event') as stream:
                    self.restore_games()
                    self.connected = True
                    for line in stream:
                        if not line.strip():
                            continue
                        event = json.loads(line)
                        self.event(event)
            except HTTPError as exc:
                self.connected = False
                LOG.warning('Lichess HTTP %s', exc.code)
                if exc.code in (401, 403):
                    raise RuntimeError('Check the token and bot:play permission') from None
                self.stop.wait(60 if exc.code == 429 else 3)
            except (URLError, OSError, ValueError):
                self.connected = False
                LOG.warning('Connection interrupted; reconnecting')
                self.stop.wait(3)
            else:
                self.connected = False
                self.stop.wait(3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--token-file', type=Path, default=layout.SECRETS / 'token_lichess.txt')
    parser.add_argument('--model-path', type=Path, default=layout.PRODUCTION / DEFAULT_MODEL)
    parser.add_argument('--strategy', choices=['model', 'mcts', 'hybrid', 'stockfish'], default='mcts')
    parser.add_argument('--ponder', action=argparse.BooleanOptionalAction, help='Predict one opponent reply and search while waiting')
    parser.add_argument('--ponder-seconds', type=float, default=5., help='Maximum background seconds per reply')
    parser.add_argument('--simulations', type=int, default=4000, help='Base MCTS simulations (default 4000, up to 2x with clock advantage)')
    parser.add_argument('--depth', type=int, default=DEFAULT_DEPTH,
                        help='Base depth in plies for model and mate search (up to two extra model plies beyond the clock target, depth 1 stays fixed)')
    parser.add_argument('--opening', choices=OPTIONS, default='auto', help='Default auto plays 1.e4 as White and 1...c5 against e4, then uses the book')
    parser.add_argument('--book-moves', type=int, choices=range(1,21), default=8, help='Full moves in book')
    parser.add_argument('--rust-arena', action='store_true', help='Use experimental arena storage and GIL-free PUCT')
    parser.add_argument('--incremental-encoding', action='store_true', help='Update changed feature cells within each batch')
    parser.add_argument('--tree-workers', type=int, choices=range(1,9), default=1,
                        help='Experimental Rust workers replaying branches of the same tree')
    parser.add_argument('--double-buffer', action='store_true', help='Stage two GPU microbatches in native MCTS')
    parser.add_argument('--tune-batches', action='store_true', help='Adjust dynamic batches to measured GPU throughput')
    parser.add_argument('--mcts-workers', type=int, choices=range(1,17), default=1,
                        help='Parallel Rust legal move generation for MCTS leaves')
    parser.add_argument('--ponder-workers', type=int, choices=range(1,5), default=1,
                        help='Concurrent speculative MCTS lines sharing one inference queue')
    parser.add_argument('--dynamic-batches', action='store_true', help='Adapt MCTS batches to search stability, occupancy and remaining time')
    from models.accelerated import BACKENDS, configure_bot
    parser.add_argument('--inference-backend', choices=BACKENDS, default='auto',
                        help='Use a local benchmark recommendation or select an inference runtime')
    parser.add_argument('--mcts-batch-size', type=int, help='Batch cap (default 32 fixed or 128 with --dynamic-batches)')
    parser.add_argument('--threads', type=int, default=8, help='PyTorch CPU threads')
    parser.add_argument('--allow-rated', action='store_true', help='Also accept rated challenges')
    parser.add_argument('--max-games', type=int, default=1,
                        help='Maximum simultaneous games to accept or start (default 1)')
    parser.add_argument('--clock', choices=CLOCKS, help='Clock for outgoing challenges only (default 3+2)')
    parser.add_argument('--auto-challenge', action='store_true', help='Automatically challenge online BOTs rated above 2000 to rated games (default 3+2)')
    parser.add_argument('--review-games', action=argparse.BooleanOptionalAction, default=True,
                        help='Queue offline Stockfish review after each finished game')
    parser.add_argument('--check', action='store_true', help='Check account/model without accepting or playing games')
    args = parser.parse_args()
    if args.max_games < 1:
        parser.error('--max-games must be positive')
    if args.max_games > 1 and args.strategy == 'stockfish':
        parser.error('One Stockfish UCI session can only play one game at a time')
    if args.ponder is None:
        args.ponder = args.strategy in ('model', 'hybrid') and args.depth > 1
    if not math.isfinite(args.ponder_seconds) or args.ponder_seconds <= 0:
        parser.error('--ponder-seconds must be finite and positive')
    if args.depth < 1:
        parser.error('--depth must be positive')
    if args.simulations < 1:
        parser.error('--simulations must be positive')
    if args.tune_batches:
        args.dynamic_batches = True
    if args.double_buffer and args.mcts_batch_size is None:
        args.dynamic_batches = True
    if args.double_buffer and args.mcts_batch_size is not None and args.mcts_batch_size < 64:
        parser.error('--double-buffer requires batch size >= 64')
    if args.mcts_batch_size is None:
        args.mcts_batch_size = 128 if args.dynamic_batches else 32
    if args.dynamic_batches and args.mcts_batch_size > 128:
        parser.error('--dynamic-batches supports a maximum batch size of 128')
    if not 1 <= args.mcts_batch_size <= 256:
        parser.error('--mcts-batch-size must be between 1 and 256')
    if args.threads < 1:
        parser.error('--threads must be positive')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    token = args.token_file.read_text().strip()
    if not token:
        parser.error('Token file is empty')
    api = API(token)
    account = api.request('/api/account')
    if account.get('title') != 'BOT':
        parser.error('Token must belong to a BOT account')
    import torch
    from core.chess_ai import ChessAI
    torch.set_num_threads(args.threads)
    bot = ChessAI(default_strategy=args.strategy, shared_inference=True,
                  inference_path=args.model_path)
    try:
        runtime = configure_bot(bot, args.inference_backend, args.model_path)
    except Exception:
        if args.inference_backend != 'auto':
            raise
        LOG.exception('Automatic backend unavailable, keeping PyTorch')
        runtime = 'torch'
    LOG.info('Inference backend=%s device=%s', runtime, bot.device)
    from search.tactical_kernels import backend as tactics_backend
    from search.alpha_beta import native_enabled
    LOG.info('Tactical search=%s alpha-beta=%s', 'Rust' if tactics_backend else 'Python/Cython',
             'Rust' if native_enabled() else 'Python')
    if args.strategy == 'mcts':
        bot.mcts.batch_size = args.mcts_batch_size
        bot.mcts.dynamic_batches = args.dynamic_batches
        m = bot.mcts
        m.arena = m.arena or args.rust_arena
        m.incremental = m.incremental or args.incremental_encoding
        if (m.arena or m.incremental) and not hasattr(m.rust, 'ArenaNode'):
            parser.error('Rebuild Rust MCTS with scripts/build_mcts_rust.sh')
        if args.tree_workers > 1 or args.double_buffer or m.arena or m.incremental:
            if not hasattr(getattr(m.rust, "Rollouts", None), "parallel"):
                parser.error('Rebuild Rust MCTS with scripts/build_mcts_rust.sh')
            m.rust_tree = m.rust_board = m.rust_rollouts = m.rust_tt = m.rust_pipeline = True
            m._cache = m.new_cache()
        LOG.info("Rust arena=%s delta=%s buffer=%s tree workers=%d", m.arena, m.incremental,
                 m.zero_copy and getattr(m.rust, "BUFFER", False), args.tree_workers)
        m.tree_workers = args.tree_workers
        m.double_buffer = args.double_buffer
        m.tune_batches = args.tune_batches
        if args.double_buffer and not m.compact_policy:
            parser.error('--double-buffer requires CHESS_RUST_POLICY=1')
        if (m.double_buffer or m.tune_batches) and m.device.type not in ('mps', 'cuda'):
            LOG.warning('GPU batching options inactive on %s', m.device)
        m.set_leaf_workers(args.mcts_workers)
        m.ponder_workers = args.ponder_workers
        LOG.info('MCTS leaf workers=%d ponder workers=%d', args.mcts_workers, args.ponder_workers)
        LOG.info('MCTS legal moves=%s tree=%s rollouts=%s cache=%s control=%s',
                 'Rust' if m.rust else 'python-chess',
                 'Rust' if m.rust_tree and hasattr(m.rust, 'Node') else 'standard',
                 'Rust' if m.rust_rollouts and hasattr(m.rust, 'Rollouts') else 'Python',
                 'Python' if isinstance(m._cache, dict) else 'Rust',
                 'Rust' if (m.rust_control and m.rust_tree and m.rust_board and m.rust_rollouts
                            and m.rust_pipeline and hasattr(getattr(m.rust, 'Rollouts', None), 'run'))
                 else 'Python')
    bot.model_id = args.model_path.name
    bot.opening_config = (args.opening, args.book_moves)
    LOG.info('Opening: %s, limit: %d full moves', *bot.opening_config)
    bot.mcts.c_puct = MODELS[bot.model_id][2] if bot.model_id in MODELS else 0.75
    mode_desc = f'mcts (base {args.simulations} sim, batch={"adaptive up to " if args.dynamic_batches else ""}{bot.mcts.batch_size}, c_puct={bot.mcts.c_puct})' if args.strategy == 'mcts' else 'model adaptive top_n=3..7'
    if args.strategy == 'hybrid':
        mode_desc = f'hybrid MCTS (cap {min(args.simulations, HYBRID_CAP)}) + alpha-beta'
    if args.ponder:
        mode_desc += f' | ponder {args.ponder_seconds:g}s'
    mode_desc += f' | base depth={args.depth} plies, adaptive clocks'
    LOG.info('Account: %s | model: %s | %s | %s', account['username'], args.model_path.name, mode_desc, bot.device)
    if args.check:
        # Keep checking the actual inference path even when a book is installed.
        bot.opening_config = ('off', 8)
        move = choose_move(bot, chess.Board(), args.strategy, args.simulations, depth=args.depth)
        if move not in chess.Board().legal_moves:
            raise RuntimeError('Invalid smoke-test move')
        LOG.info('Check OK. No game started or move sent. Local initial-position move: %s', move)
        return
    history_dir = layout.OUTPUTS / 'matchmaking'
    history_dir.mkdir(parents=True, exist_ok=True)
    from runtime.job_supervisor import lock_file
    try:
        account_lock = lock_file(history_dir / (account['id'].lower() + '.lock'))
    except RuntimeError:
        parser.error('Another local bot is already running for this account')
    history = History(history_dir / (account['id'].lower() + '.sqlite3'))
    runner = Runner(
        api,
        bot,
        account['id'].lower(),
        args.allow_rated,
        args.auto_challenge,
        strategy=args.strategy,
        simulations=args.simulations,
        depth=args.depth,
        history=history,
        clock=args.clock,
        max_games=args.max_games,
        ponder_seconds=args.ponder_seconds if args.ponder else 0,
    )
    runner.review_games = args.review_games
    LOG.info(
        'Online. Accepting standard %s challenges at any rating and time control (auto-challenge >2000: %s).',
        'casual/rated' if runner.allow_rated else 'casual',
        'ON' if args.auto_challenge else 'OFF',
    )
    LOG.info('Maximum concurrent games=%d outgoing clock=%s', args.max_games, args.clock or '3+2')
    try:
        if args.strategy == 'mcts' and args.max_games > 1:
            from search.shared_inference import SharedInference
            with SharedInference(bot.mcts.model, bot.mcts.device, wait_ms=.20, cache_size=4096) as queue:
                runner.inference = queue
                try:
                    runner.run()
                finally:
                    runner.stop.set()
                    if runner.current_ponder:
                        runner.current_ponder.cancel.set()
                    LOG.info('Shared inference batches=%d positions=%d reused=%d',
                             queue.batches, queue.rows, queue.reused)
        else:
            runner.run()
    except KeyboardInterrupt:
        runner.stop.set()
        if runner.current_ponder:
            runner.current_ponder.cancel.set()
            runner.ponder_worker.join(timeout=1)
        LOG.info('Stopped. Any unfinished games remain on Lichess; restart to reconnect.')
    finally:
        account_lock.close()


if __name__ == '__main__':
    main()
