"""Exact, iterative mate search for play. Depth counts individual plies."""
import time
import chess
from search.native_search import search

DEFAULT_DEPTH = 3


def forced_mate(board, depth=DEFAULT_DEPTH, deadline=None, *, cancel=None):
    """Return (move, mate in N) only when every legal defense was refuted."""
    if depth < 1:
        raise ValueError("depth must be positive")
    work = board.copy()

    def expired():
        return (cancel is not None and cancel.is_set()) or (deadline is not None and time.monotonic() >= deadline)

    def drawn():
        return work.is_repetition(3) or work.is_fifty_moves() or work.is_insufficient_material()

    def attack(plies):
        # Even at the horizon, test every legal check, regardless of policy rank.
        if plies == 1:
            if search is not None and type(work) is chess.Board:
                king = work.king(not work.turn)
                if king is not None:
                    return search.mate_in_one(work, king)
            for move in work.legal_moves:
                if work.gives_check(move):
                    work.push(move)
                    mate = work.is_checkmate()
                    work.pop()
                    if mate:
                        return move
            return None

        for move in work.legal_moves:
            if expired():
                raise TimeoutError
            work.push(move)
            wins = not drawn() and defend(plies - 1)
            work.pop()
            if wins:
                return move
        return None

    def defend(plies):
        has_reply = False
        for reply in work.legal_moves:
            if expired():
                raise TimeoutError
            has_reply = True
            work.push(reply)
            wins = not drawn() and attack(plies - 1)
            work.pop()
            if not wins:
                return False
        return has_reply or work.is_checkmate()

    # Each iteration adds one defense and one attacking move. On timeout
    # only the private board is discarded, never the caller's game history.
    try:
        for plies in range(1, depth + 1, 2):
            move = attack(plies)
            if move:
                return move, (plies + 1) // 2
    except TimeoutError:
        pass
    return None
