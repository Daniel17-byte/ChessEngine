"""Exact, iterative mate search for play. Depth counts individual plies."""
import time
from itertools import chain
import chess
from search import clock as timing
from search.native_search import search
from search import tactical_kernels as kernels

DEFAULT_DEPTH = 3


def mate_plan(board, depth, seconds):
    """Bounded targets for timed play only. Do not extend explicit depth one."""
    if timing.standard(board):
        return timing.backend.mate_plan(kernels.key(board), depth, seconds)
    pieces = board.occupied.bit_count()
    if depth <= 1 or seconds < .5 or pieces > 20:
        return depth, .25
    target = (17 if pieces <= 5 else 15 if pieces <= 7 else 11 if pieces <= 10
              else 9 if pieces <= 14 else 7)
    from fastgame.tactics import balance
    heavy = (board.queens | board.rooks) & board.occupied_co[board.turn]
    converting = pieces <= 14 and heavy and balance(board) >= 200
    share = .50 if converting and seconds >= 3 else .25
    return max(depth, target), share


def forced_mate(board, depth=DEFAULT_DEPTH, deadline=None, *, cancel=None, stats=None):
    """Return (move, mate in N) only when every legal defense was refuted."""
    if depth < 1:
        raise ValueError("depth must be positive")
    work = board.copy()
    # Horizon checks are independent of prior history (mate ends the game).
    # At deeper nodes reuse only move ordering, never a path-dependent win.
    horizon = {}
    refutations = {}
    if stats is not None:
        stats.update(completed=0, hits=0)
        stats.pop('rust_nodes', None)

    def expired():
        return (cancel is not None and cancel.is_set()) or (deadline is not None and time.monotonic() >= deadline)

    def drawn():
        return work.is_repetition(3) or work.is_fifty_moves() or work.is_insufficient_material()

    def mate_one():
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

    def attack(plies):
        # Even at the horizon, test every legal check, regardless of policy rank.
        if plies == 1:
            if depth < 5:
                return mate_one()
            key = work._transposition_key()
            if key in horizon:
                if stats is not None:
                    stats['hits'] += 1
                return horizon[key]
            move = mate_one()
            if len(horizon) < 32768:
                horizon[key] = move
            return move

        if expired():
            raise TimeoutError
        moves = work.legal_moves
        if plies >= 5:
            moves = sorted(moves, key=lambda m: (work.gives_check(m), bool(m.promotion),
                                                  work.is_capture(m)), reverse=True)
        for move in moves:
            if expired():
                raise TimeoutError
            work.push(move)
            # A proven draw/loss for the attacker cannot be a forced mate.
            if (plies >= 5 and not work.halfmove_clock and work.occupied.bit_count() <= 6):
                from search.endgames import table_value
                outcome = table_value(work)
                if outcome is not None and outcome >= 0 and not work.is_checkmate():
                    work.pop()
                    continue
            wins = not drawn() and defend(plies - 1)
            work.pop()
            if wins:
                return move
        return None

    def defend(plies):
        has_reply = False
        key = work._transposition_key() if depth >= 5 else None
        first = refutations.get(key)
        replies = work.legal_moves
        if first is not None:
            replies = chain((first,), (m for m in work.legal_moves if m != first))
        for reply in replies:
            if expired():
                raise TimeoutError
            has_reply = True
            work.push(reply)
            wins = not drawn() and attack(plies - 1)
            work.pop()
            if not wins:
                if key is not None and len(refutations) < 16384:
                    refutations[key] = reply
                return False
        return has_reply or work.is_checkmate()

    # Each iteration adds one defense and one attacking move. On timeout
    # only the private board is discarded, never the caller's game history.
    try:
        for plies in range(1, depth + 1, 2):
            # Keep mate in one available even after a timeout. At larger
            # depths retain the existing Syzygy shortcut for sparse endings.
            native = None
            if (plies <= 31 and kernels.standard(board) and 0 <= board.halfmove_clock < 100
                    and (plies < 5 or board.occupied.bit_count() > 6 + plies - 4)):
                if plies > 1 and expired():
                    raise TimeoutError
                keys = kernels.history(board, plies)
                seconds = kernels.remaining(deadline) if plies > 1 else None
                native = kernels.backend.mate_iteration(keys, board.halfmove_clock, plies,
                                                        seconds, cancel if plies > 1 else None)
            if native is None:
                move = attack(plies)
            else:
                found, nodes = native
                move = chess.Move(*found) if found else None
                if stats is not None:
                    stats['rust_nodes'] = stats.get('rust_nodes', 0) + nodes
            if stats is not None:
                stats['completed'] = plies
            if move:
                return move, (plies + 1) // 2
    except TimeoutError:
        pass
    return None


def forcing_mate(board, plies, deadline, cancel=None):
    """Prove a longer checking sequence, allowing a quiet first move in endings."""
    if (kernels.standard(board) and hasattr(kernels.backend, 'checking_line')
            and 1 <= plies <= 31 and 0 <= board.halfmove_clock <= 150):
        try:
            result = kernels.backend.checking_line(kernels.history(board, plies), board.halfmove_clock,
                                                   plies, kernels.remaining(deadline), cancel)
        except TimeoutError:
            return None
        if result is not None:
            line, _ = result
            return (chess.Move(*line[0]), line[1]) if line else None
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
