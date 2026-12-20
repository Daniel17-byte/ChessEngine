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


def forcing_mate(board, plies, deadline, cancel=None):
    """Prove a longer checking sequence, allowing a quiet first move in endings."""
    work = board.copy()

    def visit(left, attacking):
        if time.monotonic() >= deadline or (cancel is not None and cancel.is_set()):
            raise TimeoutError
        if work.is_checkmate():
            return 0 if not attacking else None
        if (not left or work.is_insufficient_material() or work.is_fifty_moves()
                or work.is_repetition(3)):
            return None
        if attacking and left == 1:
            return 1 if forced_mate(work, 1) else None
        moves = list(work.legal_moves)
        if attacking:
            moves = [m for m in moves if work.gives_check(m)]
        longest = None
        for move in moves:
            work.push(move)
            try:
                result = visit(left - 1, not attacking)
            finally:
                work.pop()
            if attacking and result is not None:
                return result + 1
            if not attacking:
                if result is None:
                    return None
                longest = max(longest or 0, result)
        return longest

    try:
        moves = sorted(board.legal_moves, key=board.gives_check, reverse=True)
        for move in moves:
            if not board.gives_check(move) and board.occupied.bit_count() > 10:
                break
            work.push(move)
            result = visit(plies - 1, False)
            work.pop()
            if result is not None:
                return move, result + 1
    except TimeoutError:
        pass
    return None
