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
OPTIONS = {'auto': 'Automat', **{k: v[0] for k, v in LINES.items()}, 'off': 'Dezactivată'}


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


def book_move(board, config, model=None, opponent=None):
    name, count = config
    ply = len(board.move_stack)
    if (name == 'off' or ply >= count * 2 or board.chess960 or
            board.ply() != ply or board.root().fen() != chess.STARTING_FEN or board.is_repetition(2)):
        return None
    lines = {k: line[ply] for k, line in MOVES.items()
             if ply < len(line) and line[:ply] == board.move_stack}
    if name in lines:
        return lines[name]
    book = reader()
    if book is None:
        return random.choice(list(lines.values())) if lines else None
    entries = [e for e in book.find_all(board) if e.weight > 0]
    if not entries:
        return None
    # Ignore near-zero entries included by the book author as rare sidelines.
    minimum = max(e.weight for e in entries) * .05
    entries = [e for e in entries if e.weight >= minimum]
    weights = [e.weight for e in entries]
    if name == 'auto' and model:
        from search.opening_stats import multiplier
        prefix = ''.join(m.uci() + ' ' for m in board.move_stack)
        weights = [e.weight * multiplier(model, opponent, prefix + e.move.uci()) for e in entries]
    return random.choices([e.move for e in entries], weights=weights, k=1)[0]
