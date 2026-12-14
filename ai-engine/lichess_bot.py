"""Lichess BOT bridge: one policy inference per move, no search or MCTS."""
import argparse
import json
import logging
import threading
import time
import random
from urllib.parse import urlencode, quote
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import chess

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger('lichess-bot')


class API:
    def __init__(self, token):
        self.headers = {'Authorization': 'Bearer '+token, 'Accept': 'application/json'}

    def open(self, path, post=False, data=None):
        return urlopen(Request('https://lichess.org'+path, headers=self.headers,
                              data=urlencode(data).encode() if data is not None else (b'' if post else None)), timeout=30)

    def request(self, path, post=False, data=None):
        with self.open(path, post, data) as response:
            return json.load(response)

    def stream(self, path):
        with self.open(path) as response:
            for line in response:
                if line.strip():
                    yield json.loads(line)


def policy_move(bot, board):
    # Explicit arguments ensure later changes to ChessAI defaults cannot enable search.
    return bot.get_best_move_from_model(board, top_n=1, depth=1)


def board_from_state(initial_fen, state):
    board = chess.Board() if initial_fen == 'startpos' else chess.Board(initial_fen)
    for uci in state.get('moves', '').split():
        board.push_uci(uci)
    return board


def challenge_allowed(challenge, allow_rated=False):
    return (challenge.get('variant', {}).get('key') == 'standard'
            and challenge.get('speed') in ('bullet', 'blitz', 'rapid', 'classical')
            and (allow_rated or not challenge.get('rated', False)))


class Runner:
    def __init__(self, api, bot, account_id, allow_rated=False, auto_challenge=False):
        self.api, self.bot, self.account_id = api, bot, account_id
        self.allow_rated = allow_rated or auto_challenge
        self.auto_challenge = auto_challenge
        self.recent_opponents = {}
        self.next_challenge = 0
        self.connected = False
        self.active = set()
        self.pending = None
        self.pending_until = 0
        self.lock = threading.Lock()
        self.inference_lock = threading.Lock()
        self.stop = threading.Event()

    def game(self, game_id):
        try:
            while not self.stop.is_set():
                try:
                    color, initial_fen = None, 'startpos'
                    submitted = None
                    for event in self.api.stream('/api/bot/game/stream/'+game_id):
                        if self.stop.is_set(): return
                        if event['type'] == 'gameFull':
                            color = event['white'].get('id', '').lower() == self.account_id
                            initial_fen = event.get('initialFen', 'startpos')
                            state = event['state']
                        elif event['type'] == 'gameState':
                            state = event
                        else:
                            continue
                        if state.get('status') not in ('created', 'started'):
                            LOG.info('Game %s finished: %s', game_id, state.get('status'))
                            return
                        if color is None: continue
                        board = board_from_state(initial_fen, state)
                        moves = state.get('moves', '')
                        if board.turn != color or board.is_game_over() or submitted == moves:
                            continue
                        with self.inference_lock:
                            move = policy_move(self.bot, board)
                        if move is None or move not in board.legal_moves:
                            raise ValueError('Model returned an illegal move')
                        # On uncertain delivery, reconnect and reconstruct the server position.
                        self.api.request(f'/api/bot/game/{game_id}/move/{move.uci()}', post=True)
                        submitted = moves
                        LOG.info('%s: %s (policy only, depth=1)', game_id, move.uci())
                except HTTPError as exc:
                    if exc.code in (401,403,404):
                        LOG.error('Game %s: HTTP %s; stopping stream', game_id, exc.code)
                        return
                    LOG.warning('Game %s: HTTP %s; reconnecting', game_id, exc.code)
                    self.stop.wait(60 if exc.code == 429 else 3)
                except (URLError, OSError, ValueError):
                    LOG.warning('Game %s: stream interrupted; reconnecting', game_id)
                    self.stop.wait(3)
        finally:
            with self.lock: self.active.discard(game_id)

    def event(self, event):
        kind = event.get('type')
        if kind == 'gameStart':
            game_id = event['game']['id']
            with self.lock:
                self.pending = None
                if game_id in self.active: return
                self.active.add(game_id)
            LOG.info('Following https://lichess.org/%s', game_id)
            threading.Thread(target=self.game, args=(game_id,), daemon=True).start()
        elif kind in ('challengeCanceled', 'challengeDeclined'):
            with self.lock:
                if self.pending == event['challenge']['id']: self.pending = None
        elif kind == 'challenge':
            challenge = event['challenge']
            if challenge.get('challenger', {}).get('id', '').lower() == self.account_id: return
            with self.lock:
                busy = bool(self.active) or (self.pending is not None and time.monotonic()<self.pending_until)
                accept = not busy and challenge_allowed(challenge, self.allow_rated)
                if accept:
                    self.pending = challenge['id']
                    self.pending_until = time.monotonic()+60
            action = 'accept' if accept else 'decline'
            self.api.request(f"/api/challenge/{challenge['id']}/{action}", post=True)
            LOG.info('Challenge %s: %s', challenge['id'], action)

    def auto_step(self):
        now = time.monotonic()
        with self.lock:
            if not self.connected or self.active or now < self.next_challenge:
                return
            self.next_challenge = now + 60
        # Reconcile with Lichess before creating anything; also handles lost replies.
        playing = self.api.request('/api/account/playing').get('nowPlaying', [])
        if playing:
            for game in playing:
                self.event({'type':'gameStart', 'game':{'id':game['gameId']}})
            return
        outgoing = self.api.request('/api/challenge').get('out', [])
        if outgoing:
            with self.lock:
                expired = self.pending is not None and now >= self.pending_until
            if expired:
                for challenge in outgoing:
                    self.api.request('/api/challenge/'+challenge['id']+'/cancel', post=True)
                with self.lock: self.pending = None
                LOG.info('Unanswered challenge canceled; next opponent after cooldown')
            else:
                with self.lock:
                    if self.pending is None:
                        self.pending=outgoing[0]['id']; self.pending_until=now+60
            return
        with self.lock:
            if self.pending and now < self.pending_until: return
            self.pending = None
        account = self.api.request('/api/account')
        rating = account.get('perfs', {}).get('blitz', {}).get('rating', 1500)
        candidates = []
        for user in self.api.stream('/api/bot/online'):
            identifier = user.get('id', user.get('username','')).lower()
            if not identifier or identifier == self.account_id or user.get('disabled'):
                continue
            if now-self.recent_opponents.get(identifier, -3600) < 1800: continue
            strength = user.get('perfs', {}).get('blitz', {}).get('rating', 1500)
            candidates.append((abs(strength-rating), identifier))
        if not candidates:
            LOG.info('No eligible online BOTs; retrying in 60 seconds')
            return
        candidates.sort()
        opponent = random.choice(candidates[:10])[1]
        with self.lock:
            if self.active or self.pending: return
            self.pending = 'creating'
            self.pending_until = now+60
        self.recent_opponents[opponent] = now
        LOG.info('Challenging %s: rated standard 3+2', opponent)
        response = self.api.request('/api/challenge/'+quote(opponent, safe=''), post=True,
                                    data={'rated':'true','clock.limit':180,'clock.increment':2,
                                          'color':'random','variant':'standard'})
        identifier = response.get('challenge', response).get('id')
        with self.lock:
            if self.pending == 'creating':
                self.pending = identifier
                self.pending_until = time.monotonic()+60
        LOG.info('Challenge sent to %s; waiting for acceptance', opponent)

    def auto_loop(self):
        while not self.stop.wait(10):
            try:
                self.auto_step()
            except HTTPError as exc:
                LOG.warning('Auto-challenge HTTP %s; backing off', exc.code)
                with self.lock: self.next_challenge = time.monotonic() + (120 if exc.code==429 else 60)
                if exc.code in (401,403):
                    LOG.error('Auto-challenge stopped: check token challenge:write permission')
                    return
            except (URLError, OSError, ValueError):
                LOG.warning('Auto-challenge connection failed; will reconcile before retry')

    def run(self):
        if self.auto_challenge:
            threading.Thread(target=self.auto_loop, daemon=True).start()
        while not self.stop.is_set():
            try:
                # Online stream is opened before the auto-challenge worker proceeds.
                with self.api.open('/api/stream/event') as stream:
                    self.connected = True
                    for line in stream:
                        if not line.strip(): continue
                        event = json.loads(line)
                        self.event(event)
            except HTTPError as exc:
                self.connected = False
                LOG.warning('Lichess HTTP %s', exc.code)
                if exc.code in (401,403):
                    raise RuntimeError('Check the token and bot:play permission') from None
                self.stop.wait(60 if exc.code==429 else 3)
            except (URLError, OSError, ValueError):
                self.connected = False
                LOG.warning('Connection interrupted; reconnecting')
                self.stop.wait(3)
            else:
                self.connected = False
                self.stop.wait(3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--token-file', type=Path, default=ROOT/'token_lichess.txt')
    parser.add_argument('--model-path', type=Path, default=ROOT/'miguelV2_best.pth')
    parser.add_argument('--threads', type=int, default=8, help='PyTorch CPU threads')
    parser.add_argument('--allow-rated', action='store_true', help='Also accept rated challenges')
    parser.add_argument('--auto-challenge', action='store_true', help='Automatically challenge online BOTs to rated standard 3+2 games')
    parser.add_argument('--check', action='store_true', help='Check account/model without accepting or playing games')
    args = parser.parse_args()
    if args.threads<1: parser.error('--threads must be positive')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    token = args.token_file.read_text().strip()
    if not token: parser.error('Token file is empty')
    api = API(token)
    account = api.request('/api/account')
    if account.get('title')!='BOT': parser.error('Token must belong to a BOT account')
    import torch
    from ChessAI import ChessAI
    from ChessNet import load_chessnet_auto
    torch.set_num_threads(args.threads)
    bot = ChessAI(default_strategy='model', load_model_from_disk=False)
    bot.model = load_chessnet_auto(args.model_path, len(bot.idx_to_move), bot.device)
    bot.model.eval()
    bot.mcts.model = bot.model
    LOG.info('Account: %s | model: %s | policy only, top_n=1, depth=1 | %s',
             account['username'], args.model_path.name, bot.device)
    if args.check:
        move = policy_move(bot, chess.Board())
        if move not in chess.Board().legal_moves: raise RuntimeError('Invalid smoke-test move')
        LOG.info('Check OK. No game started or move sent. Local initial-position move: %s', move)
        return
    runner = Runner(api, bot, account['id'].lower(), args.allow_rated, args.auto_challenge)
    LOG.info('Online. Accepting standard %s challenges, one new game at a time.',
             'casual/rated' if runner.allow_rated else 'casual')
    try:
        runner.run()
    except KeyboardInterrupt:
        runner.stop.set()
        LOG.info('Stopped. Any unfinished games remain on Lichess; restart to reconnect.')


if __name__ == '__main__':
    main()
