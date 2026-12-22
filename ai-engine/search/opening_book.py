"""Per-player opening settings, shared read-only Polyglot data."""
from config import paths as layout
from functools import lru_cache
import logging
from pathlib import Path
import random

import chess
import chess.polyglot

BOOK = layout.RESOURCES / 'books/rodent.bin'
LINES = {
    'sicilian': ('Siciliană', 'e4 c5 Nf3 d6'),
    'french': ('Franceză', 'e4 e6 d4 d5'),
    'caro-kann': ('Caro-Kann', 'e4 c6 d4 d5'),
    'italian': ('Italiană', 'e4 e5 Nf3 Nc6 Bc4'),
    'spanish': ('Spaniolă', 'e4 e5 Nf3 Nc6 Bb5'),
    'queens-gambit': ('Gambitul damei', 'd4 d5 c4'),
    'kings-indian': ('Indiană a regelui', 'd4 Nf6 c4 g6'),
}
OPTIONS = {'auto': 'Automat · 1.e4 / 1...c5 după e4', **{k: v[0] for k, v in LINES.items()}, 'off': 'Dezactivată'}


def settings(data, defaults=('auto', 8)):
    name = data.get('opening', defaults[0])
    count = data.get('bookMoves', defaults[1])
    if not isinstance(name, str) or name not in OPTIONS or type(count) is not int or not 1 <= count <= 20:
        raise ValueError('Invalid opening or bookMoves (1–20)')
    return name, count


@lru_cache(maxsize=1)
def reader():
    try:
        return chess.polyglot.open_reader(BOOK)
    except (OSError, ValueError):
        logging.warning('Polyglot unavailable, using built-in opening lines')
        return None


def load_lines():
    lines = {}
    for key, (_, san) in LINES.items():
        board = chess.Board()
        for token in san.split():
            board.push_san(token)
        lines[key] = board.move_stack
    return lines


MOVES = load_lines()


def auto_sicilian(board, name):
    return (name == 'auto' and board.turn == chess.BLACK and len(board.move_stack) >= 3
            and board.move_stack[:2] == MOVES['sicilian'][:2])


def book_move(board, config, model=None, opponent=None):
    name, count = config
    ply = len(board.move_stack)
    if (name == 'off' or ply >= count * 2 or board.chess960 or
            board.ply() != ply or board.root().fen() != chess.STARTING_FEN or board.is_repetition(2)):
        return None
    # Pin only the first move for each color. Resume weighted play on move two.
    if name == 'auto' and ply < 2 and board.move_stack == MOVES['sicilian'][:ply]:
        return MOVES['sicilian'][ply]
    lines = {k: line[ply] for k, line in MOVES.items()
             if ply < len(line) and line[:ply] == board.move_stack}
    if name in lines:
        return lines[name]
    book = reader()
    sicilian = auto_sicilian(board, name)
    # Respect the repertoire when Polyglot is absent or missing the open Sicilian.
    main = sicilian and ply == 3 and board.peek() == MOVES['sicilian'][2]
    if book is None and not main:
        return random.choice(list(lines.values())) if lines else None
    entries = [e for e in book.find_all(board) if e.weight > 0] if book else []
    if main and not entries:
        return random.choices([board.parse_san(m) for m in ('d6', 'Nc6', 'e6')],
                              weights=(4, 3, 3), k=1)[0]
    if not entries:
        return None
    # Ignore near-zero entries included by the book author as rare sidelines.
    minimum = max(e.weight for e in entries) * .05
    entries = [e for e in entries if e.weight >= minimum]
    # Flatten the frequency distribution only among credible Sicilian replies.
    power = .65 if sicilian and ply <= 11 else 1.
    weights = [e.weight ** power for e in entries]
    if name == 'auto' and model:
        from search.opening_stats import multiplier
        prefix = ''.join(m.uci() + ' ' for m in board.move_stack)
        weights = [w * multiplier(model, opponent, prefix + e.move.uci())
                   for w, e in zip(weights, entries)]
    return random.choices([e.move for e in entries], weights=weights, k=1)[0]


def validate_book(bot, board, config, move, deadline=None):
    """Keep requested lines. Verify contested automatic choices without using Stockfish."""
    import time
    from search.repetition import tactical_choice
    if move is None or config[0] != 'auto':
        return move
    now = time.monotonic()
    stop = min(now + .15, deadline) if deadline is not None else now + .15
    if stop - now < .02:
        return move
    source = reader()
    entries = list(source.find_all(board)) if source is not None else []
    # Keep variety in the first few plies. Require a second opinion where
    # multiple credible book moves disagree with the policy.
    sicilian = auto_sicilian(board, config[0])
    if board.ply() >= 6 and (len(entries) > 1 or sicilian):
        policy = bot._predict_policy(board, {})
        _, top = bot._top_legal_model_moves(board, policy, 1)
        if top and top[0] != move and (sicilian or any(e.move == top[0] for e in entries)):
            checked = bot.get_best_move_from_model(board, top_n=3, depth=3,
                shortlist=[move, top[0]], deadline=stop)
            if bot.last_mate:
                return checked
            if checked == top[0] and bot.last_depth >= 2:
                logging.info("Book review %s -> %s depth=%d", move, checked, bot.last_depth)
                move = checked
    return tactical_choice(board, move, lambda: list(board.legal_moves), stop)
