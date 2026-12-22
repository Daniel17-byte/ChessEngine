"""Clock adapters for standard chess. One switch covers local play and Lichess."""
import os

import chess

from search.native_search import rust
from search.tactical_kernels import key

backend = rust if (os.getenv('CHESS_RUST_CLOCK', '1') != '0'
                   and hasattr(rust, 'clock_limits')) else None


def standard(board):
    return backend is not None and type(board) is chess.Board and not board.chess960


def clocks(state, color):
    side, other = ('w', 'b') if color else ('b', 'w')
    increment = state.get(side + 'inc') or 0
    return (state.get(side + 'time'), state.get(other + 'time'), increment,
            state.get(other + 'inc', increment) or 0)


def mcts_limits(board, deadline, remaining, review, post_book, full):
    if standard(board):
        result = backend.mcts_limits(key(board), board.fullmove_number, deadline, remaining,
                                     review, post_book, full)
        if result is not None:
            return result
    from search.mcts_defense import pressure
    stop = deadline - min(.1, remaining * .1)
    if not review or remaining < 1.5:
        return stop, None
    wide = (post_book or board.is_check() or pressure(board, board.turn) >= 3
            or pressure(board, not board.turn) >= 3
            or (board.fullmove_number >= 12 and board.occupied.bit_count() > 10))
    fraction = .16 if wide else (.10 if full else .08)
    return stop - min(3. if full else .65, remaining * fraction), stop
