"""Standard chess adapters. Variants and older extension builds retain Cython."""
import os
import time

import chess

from fastgame import tactics as reference
from fastgame.tactics import gain
from search.native_search import rust

backend = rust if (os.getenv('CHESS_RUST_TACTICS', '1') != '0'
                   and hasattr(rust, 'mate_iteration')) else None


def standard(board):
    return backend is not None and type(board) is chess.Board and not board.chess960


def key(b):
    return (b.pawns, b.knights, b.bishops, b.rooks, b.queens, b.kings,
            b.occupied_co[True], b.occupied_co[False], b.turn, b.castling_rights, b.ep_square)


def move_guard(board):
    if standard(board) and hasattr(backend, 'move_guard') and 0 <= board.halfmove_clock <= 150:
        # Twofold avoidance needs the full reversible path even after three plies.
        return backend.move_guard(reversible_keys(board), board.halfmove_clock)
    return None


def history(board, depth):
    # Three occurrences require at least eight reversible plies.
    if board.halfmove_clock + depth < 8 or not board.move_stack:
        return [key(board)]
    return reversible_keys(board)


def reversible_keys(board):
    cursor = board.copy(stack=board.halfmove_clock)
    keys = [key(cursor)]
    while cursor.move_stack:
        cursor.pop()
        keys.append(key(cursor))
    return keys[::-1]


def remaining(deadline):
    if deadline is not None:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds


def evaluation(board, name, *args, deadline=None):
    if standard(board) and hasattr(backend, name):
        remaining(deadline)
        value = getattr(backend, name)(key(board), *args)
        remaining(deadline)
        return value
    return None


def balance(board):
    value = evaluation(board, 'material', board.turn, True)
    return reference.balance(board) if value is None else value


def see(board, move, deadline=None):
    if standard(board) and move and not move.drop:
        remaining(deadline)
        value = backend.exchange(key(board), (move.from_square, move.to_square, move.promotion))
        if value is not None:
            remaining(deadline)
            return value
    return reference.see(board, move, deadline)


def ordered(board, moves, deadline=None):
    if standard(board):
        moves = list(moves)
        remaining(deadline)
        order = backend.order_moves(key(board), [(m.from_square, m.to_square, m.promotion) for m in moves])
        remaining(deadline)
        if order is not None:
            return [moves[i] for i in order]
    return reference.ordered(board, moves, deadline)


def quiet(board, depth=4, alpha=-30000, beta=30000, deadline=None):
    if (standard(board) and 0 <= depth <= 32 and 0 <= board.halfmove_clock <= 150
            and isinstance(alpha, int) and isinstance(beta, int) and -2**31 < alpha < beta < 2**31):
        value = backend.quiescence(history(board, depth), board.halfmove_clock, depth,
                                   alpha, beta, remaining(deadline))
        if value is not None:
            remaining(deadline)
            return value
    return reference.quiet(board, depth, alpha, beta, deadline)
